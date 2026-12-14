"""Minimal pure-stdlib MLP with manual backprop and Adam.

The repository core is dependency-free by design (see pyproject.toml:
"numpy/torch arrive with the GPU arms phase"), and the symbolic JEPA
ranker is a CPU-phase instrument, so its networks are tiny MLPs trained
with hand-written gradients rather than a framework. tanh hidden units,
linear output, deterministic Gaussian init from an explicit seed.

Verified by a finite-difference gradient test in
tests/test_symbolic_jepa.py — manual backprop that has never been
checked against numbers is a guess with a learning rate.
"""
from __future__ import annotations

import copy
import math
import random
from typing import List, Sequence

Vec = List[float]
Mat = List[List[float]]


def _zeros_like_W(W: List[Mat]) -> List[Mat]:
    return [[[0.0] * len(row) for row in layer] for layer in W]


def _zeros_like_b(b: List[Vec]) -> List[Vec]:
    return [[0.0] * len(layer) for layer in b]


class MLP:
    """Fully-connected net: sizes = [in, hidden..., out]."""

    def __init__(self, sizes: Sequence[int], seed: int = 0) -> None:
        if len(sizes) < 2:
            raise ValueError("MLP needs at least input and output sizes")
        rng = random.Random(seed)
        self.sizes = list(sizes)
        self.W: List[Mat] = []
        self.b: List[Vec] = []
        for fan_in, fan_out in zip(sizes[:-1], sizes[1:]):
            scale = math.sqrt(2.0 / fan_in)
            self.W.append(
                [[rng.gauss(0.0, scale) for _ in range(fan_in)] for _ in range(fan_out)]
            )
            self.b.append([0.0] * fan_out)
        # Adam state, mirrored structure.
        self._mW = _zeros_like_W(self.W)
        self._vW = _zeros_like_W(self.W)
        self._mb = _zeros_like_b(self.b)
        self._vb = _zeros_like_b(self.b)
        self._t = 0
        self._acts: List[Vec] = []
        self._pres: List[Vec] = []

    # -- forward / backward -------------------------------------------------
    def forward(self, x: Sequence[float]) -> Vec:
        acts: List[Vec] = [list(x)]
        pres: List[Vec] = []
        h = list(x)
        last = len(self.W) - 1
        for li, (W, b) in enumerate(zip(self.W, self.b)):
            z = [sum(wj * hj for wj, hj in zip(row, h)) + bj for row, bj in zip(W, b)]
            pres.append(z)
            h = z if li == last else [math.tanh(v) for v in z]
            acts.append(h)
        self._acts, self._pres = acts, pres
        return list(h)

    def backward(self, dy: Sequence[float]):
        """Gradients wrt (W, b) and wrt the input, for output-gradient dy.

        Call after forward. Returns (grads_W, grads_b, dx) where dx is
        dL/dx of the cached forward pass — required to chain one MLP into
        another (predictor -> context encoder in the JEPA trainer).
        """
        acts = self._acts
        g = list(dy)
        gW: List[Mat] = []
        gb: List[Vec] = []
        for li in range(len(self.W) - 1, -1, -1):
            inp = acts[li]
            gW.append([[g[o] * inp[i] for i in range(len(inp))] for o in range(len(g))])
            gb.append(list(g))
            if li > 0:
                W = self.W[li]
                dh = [
                    sum(W[o][i] * g[o] for o in range(len(g)))
                    for i in range(len(inp))
                ]
                # tanh'(z) = 1 - tanh(z)^2, and acts[li] holds tanh(z) outputs.
                g = [dh[i] * (1.0 - inp[i] * inp[i]) for i in range(len(dh))]
        gW.reverse()
        gb.reverse()
        # g now holds dL/dz_0 (first-layer pre-activation gradient).
        W0 = self.W[0]
        dx = [sum(W0[o][i] * g[o] for o in range(len(g))) for i in range(len(acts[0]))]
        return gW, gb, dx

    # -- optimisation -------------------------------------------------------
    def step(self, grads, lr: float = 1e-3, beta1: float = 0.9, beta2: float = 0.999) -> None:
        gW, gb = grads
        self._t += 1
        t = self._t
        eps = 1e-8
        c1 = 1.0 - beta1**t
        c2 = 1.0 - beta2**t
        for li in range(len(self.W)):
            for o in range(len(self.W[li])):
                grow, mrow, vrow, wrow = gW[li][o], self._mW[li][o], self._vW[li][o], self.W[li][o]
                for i in range(len(wrow)):
                    g = grow[i]
                    mrow[i] = beta1 * mrow[i] + (1.0 - beta1) * g
                    vrow[i] = beta2 * vrow[i] + (1.0 - beta2) * g * g
                    wrow[i] -= lr * (mrow[i] / c1) / (math.sqrt(vrow[i] / c2) + eps)
            for o in range(len(self.b[li])):
                g = gb[li][o]
                self._mb[li][o] = beta1 * self._mb[li][o] + (1.0 - beta1) * g
                self._vb[li][o] = beta2 * self._vb[li][o] + (1.0 - beta2) * g * g
                self.b[li][o] -= (
                    lr * (self._mb[li][o] / c1) / (math.sqrt(self._vb[li][o] / c2) + eps)
                )

    # -- parameter copying / EMA (stop-gradient target encoder) -------------
    def copy_from(self, other: "MLP") -> None:
        if other.sizes != self.sizes:
            raise ValueError("architecture mismatch")
        self.W = copy.deepcopy(other.W)
        self.b = copy.deepcopy(other.b)
        self._mW = _zeros_like_W(self.W)
        self._vW = _zeros_like_W(self.W)
        self._mb = _zeros_like_b(self.b)
        self._vb = _zeros_like_b(self.b)
        self._t = 0

    def ema_update(self, other: "MLP", tau: float) -> None:
        """self <- tau*self + (1-tau)*other (other is the online encoder)."""
        for li in range(len(self.W)):
            for o in range(len(self.W[li])):
                srow, orow = self.W[li][o], other.W[li][o]
                for i in range(len(srow)):
                    srow[i] = tau * srow[i] + (1.0 - tau) * orow[i]
            for o in range(len(self.b[li])):
                self.b[li][o] = tau * self.b[li][o] + (1.0 - tau) * other.b[li][o]


def mse_grad(pred: Sequence[float], target: Sequence[float]) -> Vec:
    """Gradient of mean((pred-target)^2) wrt pred."""
    n = len(pred)
    return [2.0 * (p - t) / n for p, t in zip(pred, target)]


def mse(pred: Sequence[float], target: Sequence[float]) -> float:
    return sum((p - t) ** 2 for p, t in zip(pred, target)) / len(pred)
