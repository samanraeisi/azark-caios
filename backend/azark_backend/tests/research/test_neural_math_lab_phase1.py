"""
Unit test suite for AZARK Neural Mathematics Lab (NML) Phase 1.
Validates all 9 mathematical and data contract scenarios without external dependencies.
"""

import sys
from pathlib import Path
import numpy as np

# Ensure project root is present in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from research.neural_math_lab.mlp import (
    MLPConfig,
    NumpyMLP,
    relu,
    stable_softmax,
)
from research.neural_math_lab.data import (
    prepare_digits_input,
    validate_labels,
    generate_synthetic_smoke_data,
    load_optional_sklearn_digits,
)


def run_all_tests():
    print("\n--- RUNNING NML PHASE 1 UNIT TESTS ---")

    config = MLPConfig(input_size=64, hidden_size=32, output_size=10, seed=123)
    mlp = NumpyMLP(config)

    # ------------------------------------------------------------------
    # Test 1: Parameter shapes are exactly (64, 32), (1, 32), (32, 10), (1, 10)
    # ------------------------------------------------------------------
    assert mlp.W1.shape == (64, 32), f"W1 shape mismatch: {mlp.W1.shape}"
    assert mlp.b1.shape == (1, 32), f"b1 shape mismatch: {mlp.b1.shape}"
    assert mlp.W2.shape == (32, 10), f"W2 shape mismatch: {mlp.W2.shape}"
    assert mlp.b2.shape == (1, 10), f"b2 shape mismatch: {mlp.b2.shape}"
    assert np.all(mlp.b1 == 0.0), "b1 should be initialized to zero"
    assert np.all(mlp.b2 == 0.0), "b2 should be initialized to zero"
    print("[PASS] Test 1: Parameter tensor shapes match contract exactly.")

    # ------------------------------------------------------------------
    # Test 2: Single image (1, 64) and batch (N, 64) produce documented output shape
    # ------------------------------------------------------------------
    x_single = np.ones((1, 64))
    res_single = mlp.forward(x_single)
    assert res_single.logits.shape == (1, 10)
    assert res_single.probabilities.shape == (1, 10)
    assert res_single.hidden_activations.shape == (1, 32)

    x_batch = np.ones((17, 64))
    res_batch = mlp.forward(x_batch)
    assert res_batch.logits.shape == (17, 10)
    assert res_batch.probabilities.shape == (17, 10)
    assert res_batch.hidden_activations.shape == (17, 32)
    print("[PASS] Test 2: Single item and arbitrary batch forward passes produce exact shapes.")

    # ------------------------------------------------------------------
    # Test 3: ReLU output is strictly non-negative
    # ------------------------------------------------------------------
    z_neg = np.array([[-5.0, 0.0, 3.5], [-0.001, 12.0, -100.0]])
    a_neg = relu(z_neg)
    assert np.all(a_neg >= 0.0), "ReLU output contains negative values"
    assert np.all(res_batch.hidden_activations >= 0.0), "MLP hidden activations contain negative values"
    print("[PASS] Test 3: ReLU activation is strictly non-negative.")

    # ------------------------------------------------------------------
    # Test 4: Softmax values are finite, in [0, 1], and each row sums to 1.0 within tolerance
    # ------------------------------------------------------------------
    probs = res_batch.probabilities
    assert np.all(np.isfinite(probs)), "Probabilities contain non-finite numbers"
    assert np.all(probs >= 0.0) and np.all(probs <= 1.0), "Probabilities out of [0, 1] range"
    row_sums = np.sum(probs, axis=1)
    assert np.allclose(row_sums, 1.0, atol=1e-7), f"Softmax rows do not sum to 1: {row_sums}"
    print("[PASS] Test 4: Softmax probabilities are valid distributions summing to 1.0.")

    # ------------------------------------------------------------------
    # Test 5: Large positive / negative logits do not overflow or produce NaN
    # ------------------------------------------------------------------
    extreme_logits = np.array([[1000.0, 999.0, -1000.0], [-500.0, -500.0, -500.0]])
    extreme_probs = stable_softmax(extreme_logits)
    assert not np.isnan(extreme_probs).any(), "Overflow caused NaN in stable_softmax"
    assert not np.isinf(extreme_probs).any(), "Overflow caused Inf in stable_softmax"
    assert np.allclose(np.sum(extreme_probs, axis=1), 1.0, atol=1e-7)
    # The 1000.0 logit should absorb almost 100% of probability mass over -1000.0
    assert extreme_probs[0, 0] > 0.5
    print("[PASS] Test 5: Numerically stable Softmax survives extreme logit magnitudes.")

    # ------------------------------------------------------------------
    # Test 6: Seeded initialization is reproducible
    # ------------------------------------------------------------------
    mlp_a = NumpyMLP(MLPConfig(seed=999))
    mlp_b = NumpyMLP(MLPConfig(seed=999))
    mlp_diff = NumpyMLP(MLPConfig(seed=1000))

    assert np.array_equal(mlp_a.W1, mlp_b.W1), "Identical seeds produced differing W1"
    assert np.array_equal(mlp_a.W2, mlp_b.W2), "Identical seeds produced differing W2"
    assert not np.array_equal(mlp_a.W1, mlp_diff.W1), "Different seeds produced identical parameters"
    print("[PASS] Test 6: Deterministic RNG seeding is reproducible and seed-isolated.")

    # ------------------------------------------------------------------
    # Test 7: Invalid feature count, invalid rank, NaN, and infinity are rejected with clear errors
    # ------------------------------------------------------------------
    try:
        mlp.forward(np.ones((5, 63)))
        assert False, "Failed to reject invalid feature dimension 63"
    except ValueError:
        pass

    try:
        mlp.forward(np.ones((5, 8, 8)))  # Needs prepare_digits_input flattening first
        assert False, "Failed to reject rank-3 input to forward"
    except ValueError:
        pass

    nan_input = np.ones((5, 64))
    nan_input[2, 5] = np.nan
    try:
        mlp.forward(nan_input)
        assert False, "Failed to reject NaN input"
    except ValueError:
        pass

    inf_input = np.ones((5, 64))
    inf_input[1, 10] = np.inf
    try:
        mlp.forward(inf_input)
        assert False, "Failed to reject Inf input"
    except ValueError:
        pass
    print("[PASS] Test 7: Malformed inputs (dimension, rank, NaN, Inf) rejected cleanly.")

    # ------------------------------------------------------------------
    # Test 8: (N, 8, 8) and (N, 64) image inputs normalize to identical representations
    # ------------------------------------------------------------------
    rng = np.random.default_rng(42)
    raw_images = rng.integers(0, 17, size=(4, 8, 8))
    raw_flattened = raw_images.reshape(4, 64)

    norm_3d = prepare_digits_input(raw_images, pixel_scale=16.0)
    norm_2d = prepare_digits_input(raw_flattened, pixel_scale=16.0)

    assert norm_3d.shape == (4, 64)
    assert np.array_equal(norm_3d, norm_2d), "Shape-invariant normalization mismatch"
    assert np.all(norm_3d >= 0.0) and np.all(norm_3d <= 1.0)
    print("[PASS] Test 8: (N, 8, 8) and (N, 64) inputs normalize identically to [0, 1].")

    # ------------------------------------------------------------------
    # Test 9: Labels outside [0, 9] are rejected by the data validation layer
    # ------------------------------------------------------------------
    valid_labels = np.array([0, 1, 9, 4, 7])
    assert np.array_equal(validate_labels(valid_labels), valid_labels)

    try:
        validate_labels(np.array([0, 1, 10]))  # 10 is out of bounds
        assert False, "Failed to reject label 10"
    except ValueError:
        pass

    try:
        validate_labels(np.array([-1, 2, 5]))  # Negative label
        assert False, "Failed to reject negative label"
    except ValueError:
        pass

    try:
        validate_labels(np.array([1.5, 2.0]))  # Non-integer
        assert False, "Failed to reject float labels"
    except TypeError:
        pass
    print("[PASS] Test 9: Data layer strictly validates integer labels in range [0, 9].")

    # Smoke test synthetic generator & optional sklearn
    synth_X, synth_y = generate_synthetic_smoke_data(num_samples=3)
    preds = mlp.predict(synth_X)
    assert preds.shape == (3,)
    assert np.all(preds >= 0) and np.all(preds <= 9)

    sk_avail, sk_data, sk_msg = load_optional_sklearn_digits()
    print(f"[*] Optional scikit-learn adapter check: {sk_msg}")
    if sk_avail and sk_data:
        X_real, y_real = sk_data
        assert X_real.shape[1] == 64
        real_preds = mlp.predict(X_real[:10])
        assert real_preds.shape == (10,)

    print("\n[SUCCESS] ALL 9 NML PHASE 1 TESTS PASSED PERFECTLY!")


if __name__ == "__main__":
    run_all_tests()
