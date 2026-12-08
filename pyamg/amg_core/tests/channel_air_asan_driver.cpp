// Standalone ASan driver for the budgeted restriction kernel.
//
// This file is intentionally not part of the Python extension build.  Compile
// it directly with an AddressSanitizer-enabled clang++ to exercise the kernel
// without the Python allocator, so any report is attributable to
// channel_air.h rather than interpreter heap interception.

#include <cstdio>
#include <vector>

#include "../channel_air.h"

namespace {

int fail(const char *message) {
    std::fprintf(stderr, "channel_air ASan driver failure: %s\n", message);
    return 1;
}

}  // namespace

int main() {
    // Rectangular restriction: 3 coarse rows over 6 fine columns, including
    // rows wider than the budget and a row whose self column differs from its
    // row index (the realistic AIR layout).
    const std::vector<int> Rp = {0, 4, 7, 10};
    const std::vector<int> Rj = {
        0, 1, 2, 3,       // row 0, self column 0
        1, 2, 4,          // row 1, self column 2
        2, 3, 5           // row 2, self column 5
    };
    const std::vector<double> Rx = {
        1.0, -8.0, 0.2, -0.5,
        0.4, 2.0, -7.0,
        -3.0, 0.1, 4.0
    };
    const std::vector<int> Cpts = {0, 2, 5};
    const int row_budget = 1;

    std::vector<int> Tp(Rp.size());
    int status = budgeted_restriction_pass1(
        Tp.data(), static_cast<int>(Tp.size()),
        Rp.data(), static_cast<int>(Rp.size()),
        Rj.data(), static_cast<int>(Rj.size()),
        Cpts.data(), static_cast<int>(Cpts.size()),
        row_budget);
    if (status != CHANNEL_AIR_OK) {
        return fail("pass1 reported invalid input");
    }

    const int retained = Tp.back();
    std::vector<int> Tj(retained);
    std::vector<double> Tx(retained);
    int truncated = -1;
    status = budgeted_restriction_pass2(
        Tp.data(), static_cast<int>(Tp.size()),
        Tj.data(), static_cast<int>(Tj.size()),
        Tx.data(), static_cast<int>(Tx.size()),
        Rp.data(), static_cast<int>(Rp.size()),
        Rj.data(), static_cast<int>(Rj.size()),
        Rx.data(), static_cast<int>(Rx.size()),
        Cpts.data(), static_cast<int>(Cpts.size()),
        row_budget, &truncated);
    if (status != CHANNEL_AIR_OK) {
        return fail("pass2 reported invalid input");
    }
    if (truncated != 3) {
        return fail("expected every row to be truncated");
    }

    // Every retained row must keep its self entry and stay within the budget.
    for (int row = 0; row < 3; ++row) {
        int width = Tp[row + 1] - Tp[row];
        if (width != row_budget + 1) {
            return fail("row width exceeds the budget");
        }
        bool has_self = false;
        for (int k = Tp[row]; k < Tp[row + 1]; ++k) {
            if (Tj[k] == Cpts[row]) {
                has_self = true;
            }
            if (Tj[k] < 0 || Tj[k] >= 6) {
                return fail("column index outside the fine-grid dimension");
            }
        }
        if (!has_self) {
            return fail("self entry was dropped by truncation");
        }
    }

    // Reject malformed CSR instead of reading out of bounds.
    const std::vector<int> bad_Rp = {0, 9};
    std::vector<int> bad_Tp(2);
    status = budgeted_restriction_pass1(
        bad_Tp.data(), static_cast<int>(bad_Tp.size()),
        bad_Rp.data(), static_cast<int>(bad_Rp.size()),
        Rj.data(), static_cast<int>(Rj.size()),
        Cpts.data(), static_cast<int>(Cpts.size()),
        row_budget);
    if (status != CHANNEL_AIR_INVALID) {
        return fail("malformed CSR was not rejected by pass1");
    }

    std::printf("channel_air standalone ASan driver completed cleanly\n");
    return 0;
}
