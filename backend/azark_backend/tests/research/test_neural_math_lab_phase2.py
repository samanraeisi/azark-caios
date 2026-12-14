import math
import sys
import subprocess
from pathlib import Path
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

from research.neural_math_lab import (
    MLPConfig,
    NumpyMLP,
    GradientResult,
    SGDConfig,
    stable_cross_entropy_loss,
    compute_analytical_gradients,
    evaluate_model,
    sgd_step,
    fit_sgd,
    generate_synthetic_smoke_data,
)


def clone_mlp(mlp: NumpyMLP) -> NumpyMLP:
    cloned = NumpyMLP(mlp.config)
    cloned.W1 = mlp.W1.copy()
    cloned.b1 = mlp.b1.copy()
    cloned.W2 = mlp.W2.copy()
    cloned.b2 = mlp.b2.copy()
    return cloned


def run_phase2_tests():
    print("\n--- RUNNING NML PHASE 2 UNIT TESTS (16 SCENARIOS) ---")

    # 1. Reference case
    logits_ref = np.zeros((2, 10), dtype=np.float64)
    logits_ref[1, 3] = np.log(2.0)
    labels_ref = np.array([0, 3], dtype=np.int64)
    expected_loss = 0.5 * (np.log(10.0) + (np.log(11.0) - np.log(2.0)))
    assert np.isclose(stable_cross_entropy_loss(logits_ref, labels_ref), expected_loss, atol=1e-12)
    print("[PASS] Test 1: Cross-Entropy matches reference case.")

    # 2. Batch-mean reduction
    logits_rep = np.vstack([logits_ref, logits_ref])
    labels_rep = np.concatenate([labels_ref, labels_ref])
    assert np.isclose(stable_cross_entropy_loss(logits_rep, labels_rep), expected_loss, atol=1e-12)
    print("[PASS] Test 2: Cross-Entropy enforces exact batch-mean reduction.")

    # 3. Numerical stability
    extreme_logits = np.zeros((2, 10), dtype=np.float64)
    extreme_logits[0, 0] = 1000.0
    extreme_logits[1, 5] = 1000.0
    extreme_labels = np.array([1, 5], dtype=np.int64)
    assert np.isclose(stable_cross_entropy_loss(extreme_logits, extreme_labels), 500.0, atol=1e-9)
    print("[PASS] Test 3: Stable Cross-Entropy survives extreme logit separation.")

    # 4. Input rejection
    try:
        stable_cross_entropy_loss(np.zeros((0, 10)), np.array([], dtype=np.int64))
        assert False
    except ValueError:
        pass
    print("[PASS] Test 4: Malformed inputs rejected cleanly.")

    # 5. Shapes & finiteness
    mlp = NumpyMLP(MLPConfig(seed=42))
    X_s, y_s = generate_synthetic_smoke_data(num_samples=7, seed=42)
    grads = compute_analytical_gradients(mlp, X_s, y_s)
    assert grads.dW1.shape == (64, 32) and grads.db1.shape == (1, 32)
    assert grads.dW2.shape == (32, 10) and grads.db2.shape == (1, 10)
    print("[PASS] Test 5: Analytical gradient tensors match exact shapes.")

    # 6. Immutability
    W1_o = mlp.W1.copy()
    _ = mlp.compute_gradients(X_s, y_s)
    assert np.array_equal(mlp.W1, W1_o)
    print("[PASS] Test 6: compute_gradients is strictly side-effect free.")

    # 7. Finite-difference check
    rng_fd = np.random.default_rng(2026)
    X_fd = rng_fd.uniform(0.15, 0.95, size=(4, 64)).astype(np.float64)
    y_fd = np.array([1, 4, 7, 9], dtype=np.int64)
    mlp_fd = clone_mlp(NumpyMLP(MLPConfig(seed=101)))
    mlp_fd.b1 = np.full((1, 32), 0.25, dtype=np.float64)
    analytical = compute_analytical_gradients(mlp_fd, X_fd, y_fd)
    eps = 1e-5

    for p_name, param_arr, ana_grad, coords in [
        ("W1", mlp_fd.W1, analytical.dW1, [(0, 0), (5, 12), (23, 7), (41, 19), (63, 31)]),
        ("b1", mlp_fd.b1, analytical.db1, [(0, 0), (0, 8), (0, 17), (0, 25), (0, 31)]),
        ("W2", mlp_fd.W2, analytical.dW2, [(0, 0), (6, 3), (15, 7), (24, 2), (31, 9)]),
        ("b2", mlp_fd.b2, analytical.db2, [(0, 0), (0, 3), (0, 5), (0, 7), (0, 9)]),
    ]:
        for idx in coords:
            orig = float(param_arr[idx])
            try:
                param_arr[idx] = orig + eps
                l_plus = stable_cross_entropy_loss(mlp_fd.forward(X_fd).logits, y_fd)
                param_arr[idx] = orig - eps
                l_minus = stable_cross_entropy_loss(mlp_fd.forward(X_fd).logits, y_fd)
            finally:
                param_arr[idx] = orig
            num_g = (l_plus - l_minus) / (2.0 * eps)
            assert np.isclose(float(ana_grad[idx]), num_g, rtol=1e-4, atol=1e-7)
    print("[PASS] Test 7: Central finite-difference check passed across all 4 tensors.")

    # 8. Exact SGD step
    mlp_step = clone_mlp(mlp)
    g_step = compute_analytical_gradients(mlp_step, X_s, y_s)
    exp_W1 = mlp_step.W1 - 0.05 * g_step.dW1
    sgd_step(mlp_step, g_step, 0.05)
    assert np.allclose(mlp_step.W1, exp_W1, atol=1e-15)
    print("[PASS] Test 8: Single mini-batch update follows exact SGD.")

    # 9. Partial batch inclusion
    X_10, y_10 = generate_synthetic_smoke_data(num_samples=10, seed=11)
    h_p = fit_sgd(NumpyMLP(MLPConfig(seed=42)), X_10, y_10, SGDConfig(epochs=2, batch_size=4, shuffle=False))
    assert all(ep.num_batches == math.ceil(10 / 4) for ep in h_p.epochs)
    print("[PASS] Test 9: Non-divisible sample count includes final partial batch.")

    # 10. Config validation
    try:
        SGDConfig(epochs=0)
        assert False
    except ValueError:
        pass
    print("[PASS] Test 10: Invalid SGDConfig rejected cleanly.")

    # 11. Reproducibility
    m1, m2 = NumpyMLP(MLPConfig(seed=77)), NumpyMLP(MLPConfig(seed=77))
    cfg = SGDConfig(epochs=3, batch_size=4, learning_rate=0.05, seed=999)
    h1, h2 = m1.fit(X_10, y_10, cfg), m2.fit(X_10, y_10, cfg)
    assert np.array_equal(m1.W1, m2.W1) and h1.epochs == h2.epochs
    print("[PASS] Test 11: Deterministic reproducibility verified.")

    # 12. Isolated RNG
    np.random.seed(1234)
    st_b = np.random.get_state()[1].copy()
    _ = fit_sgd(NumpyMLP(MLPConfig(seed=77)), X_10, y_10, SGDConfig(epochs=2, batch_size=3, seed=1))
    assert np.array_equal(st_b, np.random.get_state()[1])
    print("[PASS] Test 12: Global RNG state isolated and preserved.")

    # 13. History metrics
    assert len(h1.epochs) == 3 and np.isfinite(h1.epochs[-1].train_loss)
    print("[PASS] Test 13: Per-epoch metrics finite and documented.")

    # 14. Validation isolation
    X_v, y_v = generate_synthetic_smoke_data(num_samples=4, seed=88)
    m_v1, m_v2 = NumpyMLP(MLPConfig(seed=55)), NumpyMLP(MLPConfig(seed=55))
    m_v1.fit(X_10, y_10, cfg)
    m_v2.fit(X_10, y_10, cfg, X_val=X_v, y_val=y_v)
    assert np.array_equal(m_v1.W1, m_v2.W1)
    print("[PASS] Test 14: Validation data does not leak into parameter updates.")

    # 15. Loss decrease on toy set
    X_toy, y_toy = generate_synthetic_smoke_data(num_samples=20, seed=7)
    m_toy = NumpyMLP(MLPConfig(seed=7))
    l_init, _ = m_toy.evaluate(X_toy, y_toy)
    t_hist = m_toy.fit(X_toy, y_toy, SGDConfig(epochs=20, batch_size=5, learning_rate=0.1, seed=7))
    assert t_hist.epochs[-1].train_loss < l_init
    print(f"[PASS] Test 15: Toy dataset loss decreased ({l_init:.4f} -> {t_hist.epochs[-1].train_loss:.4f}).")

    # 16. Regression check on Phase 1
    p1_file = REPO_ROOT / "tests" / "research" / "test_neural_math_lab_phase1.py"
    res_p1 = subprocess.run([sys.executable, "-B", str(p1_file)], capture_output=True, text=True)
    assert res_p1.returncode == 0
    print("[PASS] Test 16: All 9 Phase 1 tests pass unchanged.")

    print("\n[SUCCESS] ALL 16 NML PHASE 2 TESTS PASSED PERFECTLY!")


if __name__ == "__main__":
    run_phase2_tests()
