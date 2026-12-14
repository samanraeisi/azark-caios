"""
Data contract and formatting helpers for AZARK Neural Mathematics Lab.
Handles input validation, flattening (N, 8, 8) -> (N, 64), and optional sklearn digits adapter.
"""

from typing import Optional, Tuple
import numpy as np


def prepare_digits_input(images: np.ndarray, pixel_scale: float = 16.0) -> np.ndarray:
    """
    Validates and normalizes input digit images.
    Accepts (N, 8, 8) or (N, 64). Returns float64 array of shape (N, 64) in [0, 1].
    """
    if not isinstance(images, np.ndarray):
        raise TypeError(f"Images must be a numpy.ndarray, got {type(images)}")
    if np.isnan(images).any() or np.isinf(images).any():
        raise ValueError("Image array contains NaN or Infinite values.")

    if images.ndim == 3:
        if images.shape[1:] != (8, 8):
            raise ValueError(f"Expected image dimensions (8, 8), got {images.shape[1:]}")
        N = images.shape[0]
        flattened = images.reshape(N, 64)
    elif images.ndim == 2:
        if images.shape[1] != 64:
            raise ValueError(f"Expected flattened feature size 64, got {images.shape[1]}")
        flattened = images
    else:
        raise ValueError(f"Expected 2D or 3D image array, got rank {images.ndim}")

    if pixel_scale <= 0:
        raise ValueError("pixel_scale must be strictly positive.")

    # Normalize by documented dataset scale
    normalized = flattened.astype(np.float64) / pixel_scale
    return normalized


def validate_labels(labels: np.ndarray) -> np.ndarray:
    """
    Validates integer labels for 10-class digits [0, 9].
    """
    if not isinstance(labels, np.ndarray):
        raise TypeError(f"Labels must be a numpy.ndarray, got {type(labels)}")
    if labels.ndim != 1:
        raise ValueError(f"Labels must be 1D vector (N,), got shape {labels.shape}")
    if not np.issubdtype(labels.dtype, np.integer):
        raise TypeError("Labels must be of integer data type.")
    if np.any(labels < 0) or np.any(labels > 9):
        raise ValueError("Labels out of valid range: all labels must be in [0, 9]")
    return labels


def generate_synthetic_smoke_data(num_samples: int = 5, seed: int = 42) -> Tuple[np.ndarray, np.ndarray]:
    """
    Generates a tiny deterministic synthetic fixture strictly for forward-pass smoke tests.
    Not a learning dataset.
    """
    rng = np.random.default_rng(seed)
    raw_images = rng.integers(low=0, high=17, size=(num_samples, 8, 8))
    labels = rng.integers(low=0, high=10, size=(num_samples,))
    return prepare_digits_input(raw_images, pixel_scale=16.0), labels


def load_optional_sklearn_digits() -> Tuple[bool, Optional[Tuple[np.ndarray, np.ndarray]], str]:
    """
    Optional adapter for scikit-learn digits dataset.
    Gracefully handles absence of scikit-learn without raising an exception.
    """
    try:
        from sklearn.datasets import load_digits
        digits = load_digits()
        X = prepare_digits_input(digits.images, pixel_scale=16.0)
        y = validate_labels(digits.target)
        return True, (X, y), f"Successfully loaded {len(y)} samples from scikit-learn load_digits."
    except ImportError:
        return False, None, "scikit-learn is not installed in the environment."
    except Exception as exc:
        return False, None, f"Failed to load scikit-learn digits: {exc}"
