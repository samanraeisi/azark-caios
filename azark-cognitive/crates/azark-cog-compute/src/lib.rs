#![forbid(unsafe_code)]

//! Backend-agnostic dense linear algebra primitives and deterministic pure-Rust
//! CPU kernels for the AZARK CAIOS cognitive network.
//!
//! All reductions use fixed lane ordering so outputs are bit-exact across
//! restarts and across platforms without relying on `unsafe` code or GPU drivers.

use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Errors returned by dense primitive constructors and compute kernels.
#[derive(Debug, Error, Clone, PartialEq)]
pub enum ComputeError {
    #[error("dimension mismatch: expected {expected}, got {actual}")]
    DimensionMismatch { expected: usize, actual: usize },
    #[error("matrix buffer length {actual} does not match rows*cols ({rows}*{cols}={expected})")]
    InvalidMatrixShape {
        rows: usize,
        cols: usize,
        expected: usize,
        actual: usize,
    },
    #[error("non-finite floating-point value detected at index {index}: {value}")]
    NonFiniteValue { index: usize, value: f32 },
    #[error("empty vector/matrix dimension is not allowed for {0}")]
    EmptyDimension(&'static str),
}

/// Deterministic, cross-platform SplitMix64 PRNG (zero OS entropy, zero `unsafe`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DeterministicRng {
    state: u64,
}

impl DeterministicRng {
    pub const fn new(seed: u64) -> Self {
        Self { state: seed }
    }

    pub fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    /// Returns a deterministic uniform value in `[0.0, 1.0)`.
    pub fn next_f32_unit(&mut self) -> f32 {
        let bits = (self.next_u64() >> 40) as u32;
        (bits as f32) / ((1u32 << 24) as f32)
    }

    /// Returns a deterministic uniform value in `[-1.0, 1.0)`.
    pub fn next_f32_signed(&mut self) -> f32 {
        self.next_f32_unit() * 2.0 - 1.0
    }

    /// Returns a deterministic bounded pseudo-normal value via Irwin-Hall (sum of 6 uniforms).
    pub fn next_f32_approx_normal(&mut self) -> f32 {
        let mut sum = 0.0_f32;
        for _ in 0..6 {
            sum += self.next_f32_unit();
        }
        // Mean 3.0, std sqrt(6/12) = sqrt(0.5) ~= 0.7071
        (sum - 3.0) * std::f32::consts::SQRT_2
    }
}

/// Contiguous owned dense vector of `f32` values.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DenseVec {
    data: Vec<f32>,
}

impl DenseVec {
    pub fn zeros(len: usize) -> Self {
        Self {
            data: vec![0.0_f32; len],
        }
    }

    pub fn from_vec(data: Vec<f32>) -> Result<Self, ComputeError> {
        ensure_finite_slice(&data)?;
        Ok(Self { data })
    }

    /// Generates a deterministic seeded vector with values in `[-scale, scale)`.
    pub fn seeded(len: usize, seed: u64, scale: f32) -> Result<Self, ComputeError> {
        if !scale.is_finite() {
            return Err(ComputeError::NonFiniteValue {
                index: 0,
                value: scale,
            });
        }
        let mut rng = DeterministicRng::new(seed);
        let data = (0..len).map(|_| rng.next_f32_signed() * scale).collect();
        Ok(Self { data })
    }

    /// Generates a deterministic seeded unit-norm vector (unless `len == 0`).
    pub fn seeded_unit(
        len: usize,
        seed: u64,
        backend: &dyn ComputeBackend,
    ) -> Result<Self, ComputeError> {
        if len == 0 {
            return Err(ComputeError::EmptyDimension("seeded_unit"));
        }
        let mut rng = DeterministicRng::new(seed);
        let mut data: Vec<f32> = (0..len).map(|_| rng.next_f32_approx_normal()).collect();
        let norm = backend.l2_norm(&data)?;
        if norm > 0.0 {
            let inv = 1.0 / norm;
            for x in &mut data {
                *x *= inv;
            }
        } else {
            data[0] = 1.0;
        }
        Ok(Self { data })
    }

    pub fn len(&self) -> usize {
        self.data.len()
    }

    pub fn is_empty(&self) -> bool {
        self.data.is_empty()
    }

    pub fn as_slice(&self) -> &[f32] {
        &self.data
    }

    pub fn as_mut_slice(&mut self) -> &mut [f32] {
        &mut self.data
    }

    pub fn into_vec(self) -> Vec<f32> {
        self.data
    }

    pub fn all_finite(&self) -> bool {
        self.data.iter().all(|v| v.is_finite())
    }
}

/// Row-major contiguous dense matrix of `f32` values.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DenseMat {
    rows: usize,
    cols: usize,
    data: Vec<f32>,
}

impl DenseMat {
    pub fn zeros(rows: usize, cols: usize) -> Self {
        Self {
            rows,
            cols,
            data: vec![0.0_f32; rows * cols],
        }
    }

    pub fn from_vec(rows: usize, cols: usize, data: Vec<f32>) -> Result<Self, ComputeError> {
        let expected = rows
            .checked_mul(cols)
            .ok_or(ComputeError::InvalidMatrixShape {
                rows,
                cols,
                expected: usize::MAX,
                actual: data.len(),
            })?;
        if data.len() != expected {
            return Err(ComputeError::InvalidMatrixShape {
                rows,
                cols,
                expected,
                actual: data.len(),
            });
        }
        ensure_finite_slice(&data)?;
        Ok(Self { rows, cols, data })
    }

    /// Generates a deterministic Xavier-scaled random projection matrix (`rows x cols`).
    pub fn seeded_projection(rows: usize, cols: usize, seed: u64) -> Result<Self, ComputeError> {
        if rows == 0 || cols == 0 {
            return Err(ComputeError::EmptyDimension("seeded_projection"));
        }
        let scale = 1.0_f32 / (cols as f32).sqrt();
        let mut rng = DeterministicRng::new(seed);
        let total = rows * cols;
        let data = (0..total)
            .map(|_| rng.next_f32_approx_normal() * scale)
            .collect();
        Ok(Self { rows, cols, data })
    }

    pub fn rows(&self) -> usize {
        self.rows
    }

    pub fn cols(&self) -> usize {
        self.cols
    }

    pub fn as_slice(&self) -> &[f32] {
        &self.data
    }

    pub fn row(&self, idx: usize) -> &[f32] {
        let start = idx * self.cols;
        &self.data[start..start + self.cols]
    }

    pub fn all_finite(&self) -> bool {
        self.data.iter().all(|v| v.is_finite())
    }
}

/// Validates that every element in `values` is finite.
pub fn ensure_finite_slice(values: &[f32]) -> Result<(), ComputeError> {
    for (index, &value) in values.iter().enumerate() {
        if !value.is_finite() {
            return Err(ComputeError::NonFiniteValue { index, value });
        }
    }
    Ok(())
}

/// Backend-agnostic dense linear algebra interface for node kernels and wave passes.
pub trait ComputeBackend: Send + Sync {
    fn name(&self) -> &str;

    /// Computes dot product `sum_i lhs[i] * rhs[i]` in deterministic fixed order.
    fn dot(&self, lhs: &[f32], rhs: &[f32]) -> Result<f32, ComputeError>;

    /// Computes `out = mat * input` where `mat` is row-major `(out.len(), input.len())`.
    fn matvec(&self, mat: &DenseMat, input: &[f32], out: &mut [f32]) -> Result<(), ComputeError>;

    /// Projects `input` through a deterministic matrix into a new `DenseVec`.
    fn project(&self, mat: &DenseMat, input: &[f32]) -> Result<DenseVec, ComputeError> {
        let mut out = vec![0.0_f32; mat.rows()];
        self.matvec(mat, input, &mut out)?;
        Ok(DenseVec { data: out })
    }

    /// Computes `dst[i] += alpha * src[i]` in place.
    fn axpy_in_place(&self, alpha: f32, src: &[f32], dst: &mut [f32]) -> Result<(), ComputeError>;

    /// Computes Euclidean L2 norm `sqrt(sum_i x[i]^2)`.
    fn l2_norm(&self, x: &[f32]) -> Result<f32, ComputeError>;

    /// Applies element-wise `tanh` in place.
    fn tanh_in_place(&self, x: &mut [f32]);

    /// Applies element-wise `relu` (`max(0.0, v)`) in place.
    fn relu_in_place(&self, x: &mut [f32]);
}

/// Pure-Rust deterministic CPU backend structured for LLVM auto-vectorization.
///
/// Uses fixed 8-lane unrolled accumulators so reductions remain both fast under
/// `--release` SIMD codegen and bit-exact across runs.
#[derive(Debug, Clone, Copy, Default)]
pub struct CpuSimdBackend;

impl CpuSimdBackend {
    pub const fn new() -> Self {
        Self
    }

    /// Unchecked-shape internal 8-lane deterministic dot product on equal-length slices.
    #[inline]
    fn dot_lanes(lhs: &[f32], rhs: &[f32]) -> f32 {
        let mut acc = [0.0_f32; 8];
        let mut l_chunks = lhs.chunks_exact(8);
        let mut r_chunks = rhs.chunks_exact(8);
        for (lc, rc) in l_chunks.by_ref().zip(r_chunks.by_ref()) {
            acc[0] += lc[0] * rc[0];
            acc[1] += lc[1] * rc[1];
            acc[2] += lc[2] * rc[2];
            acc[3] += lc[3] * rc[3];
            acc[4] += lc[4] * rc[4];
            acc[5] += lc[5] * rc[5];
            acc[6] += lc[6] * rc[6];
            acc[7] += lc[7] * rc[7];
        }
        let mut tail = 0.0_f32;
        for (&l, &r) in l_chunks.remainder().iter().zip(r_chunks.remainder().iter()) {
            tail += l * r;
        }
        let s0 = acc[0] + acc[1];
        let s1 = acc[2] + acc[3];
        let s2 = acc[4] + acc[5];
        let s3 = acc[6] + acc[7];
        ((s0 + s1) + (s2 + s3)) + tail
    }
}

impl ComputeBackend for CpuSimdBackend {
    fn name(&self) -> &str {
        "cpu-simd-deterministic-v1"
    }

    fn dot(&self, lhs: &[f32], rhs: &[f32]) -> Result<f32, ComputeError> {
        if lhs.len() != rhs.len() {
            return Err(ComputeError::DimensionMismatch {
                expected: lhs.len(),
                actual: rhs.len(),
            });
        }
        let result = Self::dot_lanes(lhs, rhs);
        if !result.is_finite() {
            return Err(ComputeError::NonFiniteValue {
                index: 0,
                value: result,
            });
        }
        Ok(result)
    }

    fn matvec(&self, mat: &DenseMat, input: &[f32], out: &mut [f32]) -> Result<(), ComputeError> {
        if input.len() != mat.cols() {
            return Err(ComputeError::DimensionMismatch {
                expected: mat.cols(),
                actual: input.len(),
            });
        }
        if out.len() != mat.rows() {
            return Err(ComputeError::DimensionMismatch {
                expected: mat.rows(),
                actual: out.len(),
            });
        }
        for (row_idx, slot) in out.iter_mut().enumerate() {
            let val = Self::dot_lanes(mat.row(row_idx), input);
            if !val.is_finite() {
                return Err(ComputeError::NonFiniteValue {
                    index: row_idx,
                    value: val,
                });
            }
            *slot = val;
        }
        Ok(())
    }

    fn axpy_in_place(&self, alpha: f32, src: &[f32], dst: &mut [f32]) -> Result<(), ComputeError> {
        if !alpha.is_finite() {
            return Err(ComputeError::NonFiniteValue {
                index: 0,
                value: alpha,
            });
        }
        if src.len() != dst.len() {
            return Err(ComputeError::DimensionMismatch {
                expected: src.len(),
                actual: dst.len(),
            });
        }
        let mut s_chunks = src.chunks_exact(8);
        let mut d_chunks = dst.chunks_exact_mut(8);
        for (sc, dc) in s_chunks.by_ref().zip(d_chunks.by_ref()) {
            dc[0] += alpha * sc[0];
            dc[1] += alpha * sc[1];
            dc[2] += alpha * sc[2];
            dc[3] += alpha * sc[3];
            dc[4] += alpha * sc[4];
            dc[5] += alpha * sc[5];
            dc[6] += alpha * sc[6];
            dc[7] += alpha * sc[7];
        }
        for (&s, d) in s_chunks
            .remainder()
            .iter()
            .zip(d_chunks.into_remainder().iter_mut())
        {
            *d += alpha * s;
        }
        Ok(())
    }

    fn l2_norm(&self, x: &[f32]) -> Result<f32, ComputeError> {
        let sum_sq = Self::dot_lanes(x, x);
        if !sum_sq.is_finite() || sum_sq < 0.0 {
            return Err(ComputeError::NonFiniteValue {
                index: 0,
                value: sum_sq,
            });
        }
        Ok(sum_sq.sqrt())
    }

    fn tanh_in_place(&self, x: &mut [f32]) {
        for v in x.iter_mut() {
            *v = v.tanh();
        }
    }

    fn relu_in_place(&self, x: &mut [f32]) {
        for v in x.iter_mut() {
            *v = v.max(0.0);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seeded_primitives_are_bit_exact_and_finite() {
        let backend = CpuSimdBackend::new();
        let v1 = DenseVec::seeded_unit(256, 42, &backend).expect("seeded unit v1");
        let v2 = DenseVec::seeded_unit(256, 42, &backend).expect("seeded unit v2");
        assert_eq!(v1, v2);
        assert!(v1.all_finite());

        let norm = backend.l2_norm(v1.as_slice()).expect("l2 norm");
        assert!((norm - 1.0).abs() < 1e-5, "unit norm drifted: {norm}");

        let m1 = DenseMat::seeded_projection(64, 256, 1337).expect("mat 1");
        let m2 = DenseMat::seeded_projection(64, 256, 1337).expect("mat 2");
        assert_eq!(m1, m2);
        assert!(m1.all_finite());
    }

    #[test]
    fn dot_and_matvec_match_scalar_reference() {
        let backend = CpuSimdBackend::new();
        let lhs = DenseVec::seeded(259, 7, 1.5).expect("lhs"); // non-multiple of 8 to test tail
        let rhs = DenseVec::seeded(259, 9, 1.5).expect("rhs");

        let fast_dot = backend
            .dot(lhs.as_slice(), rhs.as_slice())
            .expect("fast dot");
        let ref_dot: f64 = lhs
            .as_slice()
            .iter()
            .zip(rhs.as_slice().iter())
            .map(|(&a, &b)| (a as f64) * (b as f64))
            .sum();
        assert!((fast_dot as f64 - ref_dot).abs() < 1e-3);

        let mat = DenseMat::seeded_projection(19, 259, 2026).expect("mat");
        let proj = backend.project(&mat, lhs.as_slice()).expect("project");
        assert_eq!(proj.len(), 19);
        assert!(proj.all_finite());

        for r in 0..mat.rows() {
            let expected: f64 = mat
                .row(r)
                .iter()
                .zip(lhs.as_slice().iter())
                .map(|(&a, &b)| (a as f64) * (b as f64))
                .sum();
            assert!(
                (proj.as_slice()[r] as f64 - expected).abs() < 1e-4,
                "row {r} mismatch"
            );
        }
    }

    #[test]
    fn axpy_and_activations_work_and_validate_shapes() {
        let backend = CpuSimdBackend::new();
        let src = vec![1.0_f32; 13];
        let mut dst = vec![-2.0_f32; 13];
        backend.axpy_in_place(0.5, &src, &mut dst).expect("axpy");
        assert!(dst.iter().all(|&v| (v - (-1.5)).abs() < 1e-6));

        backend.relu_in_place(&mut dst);
        assert!(dst.iter().all(|&v| v == 0.0));

        let mut t = vec![-100.0_f32, 0.0, 100.0];
        backend.tanh_in_place(&mut t);
        assert_eq!(t[0], -1.0);
        assert_eq!(t[1], 0.0);
        assert_eq!(t[2], 1.0);

        let err = backend.dot(&[1.0, 2.0], &[1.0]).expect_err("mismatch");
        assert!(matches!(
            err,
            ComputeError::DimensionMismatch {
                expected: 2,
                actual: 1
            }
        ));
    }

    #[test]
    fn rejects_non_finite_values() {
        let err = DenseVec::from_vec(vec![0.0, f32::NAN, 1.0]).expect_err("nan rejected");
        assert!(matches!(err, ComputeError::NonFiniteValue { index: 1, .. }));
        let err =
            DenseMat::from_vec(2, 2, vec![1.0, 2.0, f32::INFINITY, 4.0]).expect_err("inf rejected");
        assert!(matches!(err, ComputeError::NonFiniteValue { index: 2, .. }));
    }
}
