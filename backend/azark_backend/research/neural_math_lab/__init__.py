from research.neural_math_lab.mlp import (
    MLPConfig,
    ForwardResult,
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
from research.neural_math_lab.training import (
    GradientResult,
    SGDConfig,
    EpochMetrics,
    TrainingHistory,
    logsumexp_rows,
    stable_cross_entropy_loss,
    compute_analytical_gradients,
    evaluate_model,
    sgd_step,
    fit_sgd,
)

__all__ = [
    "MLPConfig",
    "ForwardResult",
    "NumpyMLP",
    "relu",
    "stable_softmax",
    "prepare_digits_input",
    "validate_labels",
    "generate_synthetic_smoke_data",
    "load_optional_sklearn_digits",
    "GradientResult",
    "SGDConfig",
    "EpochMetrics",
    "TrainingHistory",
    "logsumexp_rows",
    "stable_cross_entropy_loss",
    "compute_analytical_gradients",
    "evaluate_model",
    "sgd_step",
    "fit_sgd",
]
