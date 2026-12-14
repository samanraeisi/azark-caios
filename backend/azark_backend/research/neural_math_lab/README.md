# AZARK Neural Mathematics Lab (NML) — Phase 1 & Phase 2

## Phase 1: Forward Propagation Contract
- Input: $X \in \mathbb{R}^{N \times 64}$ (normalized $8 \times 8$ digits in $[0, 1]$)
- Layer 1: $Z_1 = X W_1 + b_1 \in \mathbb{R}^{N \times 32}$, $A_1 = \max(Z_1, 0) \in \mathbb{R}^{N \times 32}$
- Layer 2: $Z_2 = A_1 W_2 + b_2 \in \mathbb{R}^{N \times 10}$, $P = \text{Softmax}(Z_2) \in \mathbb{R}^{N \times 10}$

## Phase 2: Analytical Backpropagation, Cross-Entropy & Mini-Batch SGD

### 1. Stable Categorical Cross-Entropy (`mean` reduction)
$$m_i = \max_j Z_{2, i, j}, \quad \text{logsumexp}(Z_{2, i, :}) = m_i + \log \sum_{j=0}^{9} \exp(Z_{2, i, j} - m_i)$$
$$L = \frac{1}{N} \sum_{i=0}^{N-1} \left( \text{logsumexp}(Z_{2, i, :}) - Z_{2, i, y_i} \right)$$

### 2. Analytical Backpropagation (ReLU subgradient: $1$ if $Z_1 > 0$ else $0$)
- $dZ_2 = \frac{1}{N}(P - Y_{\text{one-hot}}) \in \mathbb{R}^{N \times 10}$
- $dW_2 = A_1^\top dZ_2 \in \mathbb{R}^{32 \times 10}, \quad db_2 = \sum_{i=0}^{N-1} dZ_{2, i, :} \in \mathbb{R}^{1 \times 10}$
- $dA_1 = dZ_2 W_2^\top \in \mathbb{R}^{N \times 32}, \quad dZ_1 = dA_1 \odot \mathbb{I}(Z_1 > 0) \in \mathbb{R}^{N \times 32}$
- $dW_1 = X^\top dZ_1 \in \mathbb{R}^{64 \times 32}, \quad db_1 = \sum_{i=0}^{N-1} dZ_{1, i, :} \in \mathbb{R}^{1 \times 32}$

### 3. Mini-Batch SGD
- Update rule: $\theta \leftarrow \theta - \eta \cdot \nabla_\theta L$
- Isolated RNG via `numpy.random.default_rng(seed)` without mutating global NumPy RNG state.
- Includes trailing partial batches ($\lceil N / \text{batch\_size} \rceil$ steps per epoch).
