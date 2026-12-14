"""
AZARK Neural Mathematics Lab (NML) — Phase 2 Training & Analytical Backpropagation.
"""

from dataclasses import dataclass, field
from typing import List, Optional, Tuple
import numpy as np

from research.neural_math_lab.mlp import NumpyMLP
from research.neural_math_lab.data import validate_labels


@dataclass(frozen=True)
class GradientResult:
    loss: float
    dW1: np.ndarray
    db1: np.ndarray
    dW2: np.ndarray
    db2: np.ndarray


@dataclass(frozen=True)
class SGDConfig:
    epochs: int = 10
    batch_size: int = 32
    learning_rate: float = 0.05
    shuffle: bool = True
    seed: Optional[int] = 42

    def __post_init__(self) -> None:
        if not isinstance(self.epochs, int) or isinstance(self.epochs, bool) or self.epochs <= 0:
            raise ValueError(f"epochs must be positive integer, got {self.epochs}")
        if not isinstance(self.batch_size, int) or isinstance(self.batch_size, bool) or self.batch_size <= 0:
            raise ValueError(f"batch_size must be positive integer, got {self.batch_size}")
        if not isinstance(self.learning_rate, (int, float)) or isinstance(self.learning_rate, bool):
            raise TypeError("learning_rate must be numeric")
        if not np.isfinite(self.learning_rate) or self.learning_rate <= 0.0:
            raise ValueError(f"learning_rate must be finite and positive, got {self.learning_rate}")
        if not isinstance(self.shuffle, bool):
            raise TypeError("shuffle must be boolean")
        if self.seed is not None and (not isinstance(self.seed, int) or isinstance(self.seed, bool)):
            raise TypeError("seed must be integer or None")


@dataclass(frozen=True)
class EpochMetrics:
    epoch: int
    train_loss: float
    train_accuracy: float
    num_batches: int
    val_loss: Optional[float] = None
    val_accuracy: Optional[float] = None


@dataclass
class TrainingHistory:
    epochs: List[EpochMetrics] = field(default_factory=list)


def logsumexp_rows(logits: np.ndarray) -> np.ndarray:
    if not isinstance(logits, np.ndarray) or logits.ndim != 2:
        raise ValueError("logits must be 2D array")
    if logits.shape[0] == 0 or logits.shape[1] == 0:
        raise ValueError("logits cannot be empty")
    if np.isnan(logits).any() or np.isinf(logits).any():
        raise ValueError("logits contain NaN or Inf")

    logits_f64 = logits.astype(np.float64, copy=False)
    row_max = np.max(logits_f64, axis=1, keepdims=True)
    shifted = logits_f64 - row_max
    return np.squeeze(row_max, axis=1) + np.log(np.sum(np.exp(shifted), axis=1))


def stable_cross_entropy_loss(logits: np.ndarray, labels: np.ndarray, num_classes: int = 10) -> float:
    if not isinstance(logits, np.ndarray) or logits.ndim != 2:
        raise ValueError("logits must be 2D array")
    N, C = logits.shape
    if N == 0:
        raise ValueError("Empty batch not supported")
    if C != num_classes:
        raise ValueError(f"Expected {num_classes} classes, got {C}")
    if np.isnan(logits).any() or np.isinf(logits).any():
        raise ValueError("logits contain NaN or Inf")

    valid_y = validate_labels(labels)
    if valid_y.shape[0] != N:
        raise ValueError(f"Batch size mismatch: {N} vs {valid_y.shape[0]}")

    logits_f64 = logits.astype(np.float64, copy=False)
    lse = logsumexp_rows(logits_f64)
    correct_logits = logits_f64[np.arange(N), valid_y]
    return float(np.mean(lse - correct_logits))


def compute_analytical_gradients(mlp: NumpyMLP, X: np.ndarray, y: np.ndarray) -> GradientResult:
    fwd = mlp.forward(X)
    N = X.shape[0]
    valid_y = validate_labels(y)
    if valid_y.shape[0] != N:
        raise ValueError("X and y sample count mismatch")

    logits = fwd.logits
    P = fwd.probabilities
    A1 = fwd.hidden_activations
    Z1 = fwd.hidden_pre_activations if fwd.hidden_pre_activations is not None else ((X @ mlp.W1) + mlp.b1)

    loss = stable_cross_entropy_loss(logits, valid_y, num_classes=mlp.config.output_size)

    Y_one_hot = np.zeros((N, mlp.config.output_size), dtype=np.float64)
    Y_one_hot[np.arange(N), valid_y] = 1.0

    dZ2 = (P - Y_one_hot) / float(N)
    dW2 = A1.T @ dZ2
    db2 = np.sum(dZ2, axis=0, keepdims=True)

    dA1 = dZ2 @ mlp.W2.T
    dZ1 = dA1 * (Z1 > 0.0).astype(np.float64)

    X_f = X.astype(np.float64, copy=False)
    dW1 = X_f.T @ dZ1
    db1 = np.sum(dZ1, axis=0, keepdims=True)

    return GradientResult(loss=loss, dW1=dW1, db1=db1, dW2=dW2, db2=db2)


def evaluate_model(mlp: NumpyMLP, X: np.ndarray, y: np.ndarray, batch_size: Optional[int] = None) -> Tuple[float, float]:
    valid_y = validate_labels(y)
    N = X.shape[0]
    if valid_y.shape[0] != N:
        raise ValueError("X and y length mismatch")

    if batch_size is None or batch_size >= N:
        fwd = mlp.forward(X)
        loss = stable_cross_entropy_loss(fwd.logits, valid_y, num_classes=mlp.config.output_size)
        preds = np.argmax(fwd.probabilities, axis=1)
        return loss, float(np.mean(preds == valid_y))

    total_loss = 0.0
    total_correct = 0
    for s_idx in range(0, N, batch_size):
        e_idx = min(s_idx + batch_size, N)
        X_b, y_b = X[s_idx:e_idx], valid_y[s_idx:e_idx]
        b_len = e_idx - s_idx

        fwd = mlp.forward(X_b)
        b_loss = stable_cross_entropy_loss(fwd.logits, y_b, num_classes=mlp.config.output_size)
        total_loss += b_loss * b_len
        total_correct += int(np.sum(np.argmax(fwd.probabilities, axis=1) == y_b))

    return float(total_loss / N), float(total_correct / N)


def sgd_step(mlp: NumpyMLP, grads: GradientResult, learning_rate: float) -> None:
    mlp.W1 -= learning_rate * grads.dW1
    mlp.b1 -= learning_rate * grads.db1
    mlp.W2 -= learning_rate * grads.dW2
    mlp.b2 -= learning_rate * grads.db2


def fit_sgd(
    mlp: NumpyMLP,
    X_train: np.ndarray,
    y_train: np.ndarray,
    config: SGDConfig,
    X_val: Optional[np.ndarray] = None,
    y_val: Optional[np.ndarray] = None,
) -> TrainingHistory:
    valid_y_train = validate_labels(y_train)
    N = X_train.shape[0]
    if valid_y_train.shape[0] != N:
        raise ValueError(f"X_train ({N}) != y_train ({valid_y_train.shape[0]})")

    has_val = (X_val is not None) or (y_val is not None)
    if has_val:
        if X_val is None or y_val is None:
            raise ValueError("Both X_val and y_val must be provided.")
        valid_y_val = validate_labels(y_val)
        if valid_y_val.shape[0] != X_val.shape[0]:
            raise ValueError("X_val and y_val count mismatch")

    rng = np.random.default_rng(config.seed)
    history = TrainingHistory()

    for epoch_idx in range(1, config.epochs + 1):
        indices = rng.permutation(N) if config.shuffle else np.arange(N)
        num_batches = 0
        for s_idx in range(0, N, config.batch_size):
            e_idx = min(s_idx + config.batch_size, N)
            b_idx = indices[s_idx:e_idx]
            grads = compute_analytical_gradients(mlp, X_train[b_idx], valid_y_train[b_idx])
            sgd_step(mlp, grads, config.learning_rate)
            num_batches += 1

        train_loss, train_acc = evaluate_model(mlp, X_train, valid_y_train, batch_size=config.batch_size)
        val_loss, val_acc = (None, None)
        if has_val and X_val is not None and y_val is not None:
            val_loss, val_acc = evaluate_model(mlp, X_val, valid_y_val, batch_size=config.batch_size)

        history.epochs.append(
            EpochMetrics(
                epoch=epoch_idx,
                train_loss=train_loss,
                train_accuracy=train_acc,
                num_batches=num_batches,
                val_loss=val_loss,
                val_accuracy=val_acc,
            )
        )
    return history
