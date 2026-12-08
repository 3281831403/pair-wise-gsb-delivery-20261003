// ASan lifecycle test for the AMR snapshot protocol.
//
// The Python snapshots in mfem/common/amr_sampling.py follow a strict
// deep-copy / explicit-release protocol.  This C++ test encodes the same
// ownership rules in native code and drives them through the three boundary
// timings required for the diffusion sampling entry point:
//
//   1. save a snapshot before refinement (deep copy, no aliasing);
//   2. read the old values after refinement (old storage stays valid,
//      new round has a different size);
//   3. read after the owning object is released (explicit expired state,
//      never a dangling dereference).
//
// Build (address sanitizer):
//   g++ -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer \
//       amr_sampling_asan.cpp -o amr_sampling_asan
//
// A clean run prints ASAN_LIFECYCLE_OK and exits 0.  Any use-after-free or
// out-of-bounds access is reported by the sanitizer and the process aborts.

#include <algorithm>
#include <cassert>
#include <cstddef>
#include <cstdio>
#include <deque>
#include <memory>
#include <numeric>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

class SnapshotExpired : public std::runtime_error {
public:
    explicit SnapshotExpired(const std::string &message)
        : std::runtime_error(message) {}
};

// Native counterpart of RoundSnapshot: owns its values and refuses reads once
// released, instead of holding a pointer into a live FE buffer.
class RoundSnapshot {
public:
    RoundSnapshot(int sequence, int mesh_revision, int num_elements,
                  std::vector<double> values,
                  std::vector<double> element_errors)
        : sequence_(sequence),
          mesh_revision_(mesh_revision),
          num_elements_(num_elements),
          values_(std::move(values)),
          element_errors_(std::move(element_errors)),
          active_(true) {
        assert(static_cast<int>(values_.size()) >= 0);
        assert(static_cast<int>(element_errors_.size()) == num_elements);
    }

    int sequence() const { return sequence_; }
    int mesh_revision() const { return mesh_revision_; }
    bool active() const { return active_; }

    std::size_t nbytes() const {
        if (!active_) {
            return 0;
        }
        return (values_.size() + element_errors_.size()) * sizeof(double);
    }

    const std::vector<double> &values() const {
        require_active("solution values");
        return values_;
    }

    const std::vector<double> &errors() const {
        require_active("element errors");
        return element_errors_;
    }

    double value_at(int index) const {
        require_active("degree of freedom");
        if (index < 0 || static_cast<std::size_t>(index) >= values_.size()) {
            throw std::out_of_range("dof index out of range");
        }
        return values_[static_cast<std::size_t>(index)];
    }

    void release() {
        if (!active_) {
            return;
        }
        active_ = false;
        // Free the native storage deterministically; any later read must go
        // through the active_ guard rather than touch this memory.
        std::vector<double>().swap(values_);
        std::vector<double>().swap(element_errors_);
    }

private:
    void require_active(const std::string &what) const {
        if (!active_) {
            throw SnapshotExpired("round " + std::to_string(sequence_) +
                                  " snapshot released; " + what +
                                  " unavailable");
        }
    }

    int sequence_;
    int mesh_revision_;
    int num_elements_;
    std::vector<double> values_;
    std::vector<double> element_errors_;
    bool active_;
};

// Native counterpart of AdaptiveSampler with a bounded two-round history.
class Sampler {
public:
    explicit Sampler(std::size_t capacity = 2) : capacity_(capacity) {
        if (capacity == 0) {
            throw std::invalid_argument("capacity must be positive");
        }
    }

    std::shared_ptr<RoundSnapshot> capture(
        int mesh_revision, std::vector<double> values,
        std::vector<double> element_errors) {
        auto snapshot = std::make_shared<RoundSnapshot>(
            next_sequence_++, mesh_revision,
            static_cast<int>(element_errors.size()), std::move(values),
            std::move(element_errors));
        if (history_.size() == capacity_) {
            history_.front()->release();
            history_.pop_front();
        }
        history_.push_back(snapshot);
        return snapshot;
    }

    std::size_t history_bytes() const {
        std::size_t total = 0;
        for (const auto &snapshot : history_) {
            total += snapshot->nbytes();
        }
        return total;
    }

    std::size_t size() const { return history_.size(); }

    std::shared_ptr<RoundSnapshot> latest() const {
        if (history_.empty()) {
            throw std::runtime_error("no snapshot captured");
        }
        return history_.back();
    }

private:
    std::size_t capacity_;
    int next_sequence_ = 0;
    std::deque<std::shared_ptr<RoundSnapshot>> history_;
};

std::vector<double> synthetic_solution(int num_dofs, int round) {
    std::vector<double> values(static_cast<std::size_t>(num_dofs));
    for (int i = 0; i < num_dofs; ++i) {
        values[static_cast<std::size_t>(i)] =
            1.0 + 0.01 * round + 1e-4 * (i % 17);
    }
    return values;
}

std::vector<double> synthetic_errors(int num_elements, int round) {
    std::vector<double> errors(static_cast<std::size_t>(num_elements));
    for (int i = 0; i < num_elements; ++i) {
        errors[static_cast<std::size_t>(i)] =
            1.0 / (1.0 + round) + 1e-3 * (i % 7);
    }
    return errors;
}

}  // namespace

int main() {
    // ---- Boundary timing 1: save before refinement ----------------------
    Sampler sampler(2);
    int mesh_revision = 0;
    int num_elements = 64;
    int num_dofs = 81;

    auto before = sampler.capture(
        mesh_revision, synthetic_solution(num_dofs, 0),
        synthetic_errors(num_elements, 0));
    const std::vector<double> observed = before->values();
    assert(observed.size() == static_cast<std::size_t>(num_dofs));
    assert(before->active());

    // ---- Boundary timing 2: read after refinement -----------------------
    // Refinement changes the FE space: more elements and dofs.
    mesh_revision = 1;
    num_elements = 112;
    num_dofs = 140;
    auto after = sampler.capture(
        mesh_revision, synthetic_solution(num_dofs, 1),
        synthetic_errors(num_elements, 1));

    assert(before->active());
    assert(after->mesh_revision() == 1);
    assert(before->values().size() == 81);
    assert(after->values().size() == 140);
    // Old observation is bit-identical to the pre-refinement copy.
    assert(before->values() == observed);
    // Values live in distinct allocations (no aliasing of the new FE space).
    assert(before->values().data() != after->values().data());

    // Control round: capture again without a refinement, so the mesh size is
    // unchanged.  The equal-sized round must be stored separately and must not
    // overwrite the previous observation.
    auto control = sampler.capture(
        1, synthetic_solution(140, 1), synthetic_errors(112, 1));
    assert(control->sequence() == after->sequence() + 1);
    assert(control->values().size() == after->values().size());
    assert(control->values().data() != after->values().data());
    // The two equal-sized rounds coexist; the oldest pre-refinement snapshot
    // is the one evicted by the two-slot history.
    assert(after->active() && control->active());
    assert(!before->active());
    assert(after->values() == synthetic_solution(140, 1));
    assert(control->values() == synthetic_solution(140, 1));

    // Second refinement evicts the first snapshot from the two-slot history.
    mesh_revision = 2;
    num_elements = 196;
    num_dofs = 241;
    auto third = sampler.capture(
        mesh_revision, synthetic_solution(num_dofs, 2),
        synthetic_errors(num_elements, 2));
    (void)third;
    assert(!before->active());
    bool expired_caught = false;
    try {
        (void)before->value_at(0);
    } catch (const SnapshotExpired &) {
        expired_caught = true;
    }
    assert(expired_caught);
    assert(sampler.size() == 2);

    // ---- Boundary timing 3: read after owner release --------------------
    {
        Sampler scoped(2);
        auto local = scoped.capture(
            0, synthetic_solution(25, 0), synthetic_errors(16, 0));
        assert(local->value_at(4) == local->values()[4]);
        scoped.capture(1, synthetic_solution(81, 1),
                       synthetic_errors(64, 1));
        // Explicit release while a shared_ptr is still held: reads must fail
        // cleanly rather than dereference freed memory.
        local->release();
        bool local_expired = false;
        try {
            (void)local->errors();
        } catch (const SnapshotExpired &) {
            local_expired = true;
        }
        assert(local_expired);
        assert(local->nbytes() == 0);
    }  // scoped sampler and all storage freed here; ASan verifies no leak/UAF.

    // Repeated long run keeps memory bounded to the last two rounds.
    Sampler long_sampler(2);
    std::size_t last_bytes = 0;
    for (int round = 0; round < 12; ++round) {
        long_sampler.capture(
            round, synthetic_solution(81 + 4 * round, round),
            synthetic_errors(64 + 3 * round, round));
        assert(long_sampler.size() <= 2);
        last_bytes = long_sampler.history_bytes();
        assert(last_bytes > 0);
    }

    std::printf("retained history bytes after 12 rounds: %zu\n", last_bytes);
    std::printf("ASAN_LIFECYCLE_OK\n");
    return 0;
}
