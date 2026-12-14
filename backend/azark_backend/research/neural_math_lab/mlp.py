"""
Core Multi-Layer Perceptron (MLP) Foundation implemented strictly from first principles
using Python standard library and NumPy. Zero high-level ML framework dependencies.
"""

from dataclasses import dataclass
from typing import Any, Optional, Tuple
import numpy as np


def relu(Z: np.ndarray) -> np.ndarray:
    """Rectified Linear Unit activation: f(z) = max(z, 0)."""
    return np.maximum(Z, 0)


def stable_softmax(Z: np.ndarray) -> np.ndarray:
    """Numerically stable Softmax along axis=1."""
    if Z.ndim != 2:
        raise ValueError(f"Expected 2D array for softmax, got shape {Z.shape}")
    if Z.shape[0] == 0 or Z.shape[1] == 0:
        raise ValueError(f"Logits array cannot be empty, got shape {Z.shape}")
    if np.isnan(Z).any() or np.isinf(Z).any():
        raise ValueError("Logits contain NaN or Infinite values.")

    shifted_Z = Z - np.max(Z, axis=1, keepdims=True)
    exp_Z = np.exp(shifted_Z)
    sum_exp_Z = np.sum(exp_Z, axis=1, keepdims=True)
    return exp_Z / sum_exp_Z


@dataclass(frozen=True)
class MLPConfig:
    input_size: int = 64
    hidden_size: int = 32
    output_size: int = 10
    seed: Optional[int] = 42


@dataclass
class ForwardResult:
    logits: np.ndarray
    hidden_activations: np.ndarray
    probabilities: np.ndarray
    hidden_pre_activations: Optional[np.ndarray] = None


class NumpyMLP:
    def __init__(self, config: Optional[MLPConfig] = None):
        self.config = config or MLPConfig()
        self.W1: np.ndarray = np.empty((0, 0))
        self.b1: np.ndarray = np.empty((0, 0))
        self.W2: np.ndarray = np.empty((0, 0))
        self.b2: np.ndarray = np.empty((0, 0))
        self.initialize_parameters()

    def initialize_parameters(self) -> None:
        rng = np.random.default_rng(self.config.seed)
        std1 = np.sqrt(2.0 / self.config.input_size)
        self.W1 = rng.normal(
            loc=0.0, scale=std1, size=(self.config.input_size, self.config.hidden_size)
        ).astype(np.float64)
        self.b1 = np.zeros((1, self.config.hidden_size), dtype=np.float64)

        std2 = np.sqrt(2.0 / self.config.hidden_size)
        self.W2 = rng.normal(
            loc=0.0, scale=std2, size=(self.config.hidden_size, self.config.output_size)
        ).astype(np.float64)
        self.b2 = np.zeros((1, self.config.output_size), dtype=np.float64)

    def forward(self, X: np.ndarray) -> ForwardResult:
        if not isinstance(X, np.ndarray):
            raise TypeError(f"Input X must be a numpy.ndarray, got {type(X)}")
        if X.ndim != 2:
            raise ValueError(f"Input X must have rank 2, got shape {X.shape}")
        if X.shape[0] == 0:
            raise ValueError("Input batch X cannot be empty.")
        if X.shape[1] != self.config.input_size:
            raise ValueError(f"Feature mismatch: expected {self.config.input_size}, got {X.shape[1]}")
        if np.isnan(X).any() or np.isinf(X).any():
            raise ValueError("Input array contains NaN or Infinite values.")

        X_f = X.astype(np.float64, copy=False)
        Z1 = (X_f @ self.W1) + self.b1
        A1 = relu(Z1)
        Z2 = (A1 @ self.W2) + self.b2
        probs = stable_softmax(Z2)

        return ForwardResult(
            logits=Z2,
            hidden_activations=A1,
            probabilities=probs,
            hidden_pre_activations=Z1,
        )

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return self.forward(X).probabilities

    def predict(self, X: np.ndarray) -> np.ndarray:
        return np.argmax(self.predict_proba(X), axis=1)

    def compute_gradients(self, X: np.ndarray, y: np.ndarray) -> Any:
        from research.neural_math_lab.training import compute_analytical_gradients
        return compute_analytical_gradients(self, X, y)

    def evaluate(self, X: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
        from research.neural_math_lab.training import evaluate_model
        return evaluate_model(self, X, y)

    def fit(self, X_train: np.ndarray, y_train: np.ndarray, sgd_config: Any, X_val: Optional[np.ndarray] = None, y_val: Optional[np.ndarray] = None) -> Any:
        from research.neural_math_lab.training import fit_sgd
        return fit_sgd(self, X_train, y_train, sgd_config, X_val=X_val, y_val=y_val)
