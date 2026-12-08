#ifndef CHANNEL_AIR_H
#define CHANNEL_AIR_H

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <vector>

#define CHANNEL_AIR_OK 0
#define CHANNEL_AIR_INVALID 1

/*
 * First pass of the budgeted directional restriction truncation.
 *
 * Given a rectangular CSR restriction operator R (nrows coarse points by n
 * fine points), count the entries that survive when every row is limited to
 * ``row_budget`` off-diagonal nonzeros plus its self entry.  The self entry
 * sits at column ``Cpts[row]`` because a restriction row index does not equal
 * its fine-grid column.  The truncated row pointer is written into Tp.
 *
 * Returns CHANNEL_AIR_OK on success and CHANNEL_AIR_INVALID on a shape or
 * argument inconsistency, so callers never read or write out of bounds.
 */
template<class I>
I budgeted_restriction_pass1(      I Tp[], const int Tp_size,
                              const I Rp[], const int Rp_size,
                              const I Rj[], const int Rj_size,
                              const I Cpts[], const int Cpts_size,
                              const I row_budget)
{
    const I nrows = Rp_size - 1;
    if (Tp_size != Rp_size || nrows < 0 || Cpts_size != nrows) {
        return CHANNEL_AIR_INVALID;
    }
    if (Rp[0] != 0) {
        return CHANNEL_AIR_INVALID;
    }

    Tp[0] = 0;
    for (I row = 0; row < nrows; ++row) {
        const I start = Rp[row];
        const I end = Rp[row + 1];
        if (end < start || end > Rj_size) {
            return CHANNEL_AIR_INVALID;
        }
        I width = end - start;
        const I capacity = row_budget + 1;
        if (width > capacity) {
            width = capacity;
        }
        Tp[row + 1] = Tp[row] + width;
    }
    return CHANNEL_AIR_OK;
}

/*
 * Second pass of the budgeted directional restriction truncation.
 *
 * Retain the self entry and the ``row_budget`` largest-magnitude
 * off-diagonal entries in each restriction row, then write the survivors back
 * in sorted column order.  The routine allocates only fixed-size scratch
 * vectors per row, keeping memory linear in the retained fill.
 *
 * Tp, Tj, Tx must describe a preallocated output CSR operator populated by
 * the first pass.  Cpts gives the fine-grid column of each row's self entry.
 * truncated_count, when non-null, receives the number of shortened rows.
 */
template<class I, class T>
I budgeted_restriction_pass2(      I Tp[], const int Tp_size,
                                   I Tj[], const int Tj_size,
                                   T Tx[], const int Tx_size,
                             const I Rp[], const int Rp_size,
                             const I Rj[], const int Rj_size,
                             const T Rx[], const int Rx_size,
                             const I Cpts[], const int Cpts_size,
                             const I row_budget,
                                   I *truncated_count)
{
    const I nrows = Rp_size - 1;
    if (Tp_size != Rp_size || nrows < 0 || Cpts_size != nrows) {
        return CHANNEL_AIR_INVALID;
    }

    struct Entry {
        I column;
        T value;
    };

    if (truncated_count != nullptr) {
        *truncated_count = 0;
    }

    for (I row = 0; row < nrows; ++row) {
        const I start = Rp[row];
        const I end = Rp[row + 1];
        if (end < start || end > Rj_size || end > Rx_size) {
            return CHANNEL_AIR_INVALID;
        }

        std::vector<Entry> kept;
        kept.reserve(static_cast<std::size_t>(end - start));
        I self_index = -1;
        for (I k = start; k < end; ++k) {
            if (Rj[k] == Cpts[row]) {
                self_index = k;
            } else {
                kept.push_back(Entry{Rj[k], Rx[k]});
            }
        }

        // Sort off-diagonal entries by descending magnitude, breaking ties by
        // column index for a deterministic truncation.
        std::sort(kept.begin(), kept.end(),
                  [](const Entry &lhs, const Entry &rhs) {
                      const T lhs_mag = std::fabs(lhs.value);
                      const T rhs_mag = std::fabs(rhs.value);
                      if (lhs_mag != rhs_mag) {
                          return lhs_mag > rhs_mag;
                      }
                      return lhs.column < rhs.column;
                  });

        if (static_cast<I>(kept.size()) > row_budget) {
            kept.resize(static_cast<std::size_t>(row_budget));
            if (truncated_count != nullptr) {
                ++(*truncated_count);
            }
        }

        std::vector<Entry> output;
        output.reserve(kept.size() + 1);
        if (self_index >= 0) {
            output.push_back(Entry{Rj[self_index], Rx[self_index]});
        }
        for (const Entry &entry : kept) {
            output.push_back(entry);
        }
        std::sort(output.begin(), output.end(),
                  [](const Entry &lhs, const Entry &rhs) {
                      return lhs.column < rhs.column;
                  });

        const I out_start = Tp[row];
        const I out_end = Tp[row + 1];
        if (out_end < out_start ||
            out_end > static_cast<I>(Tj_size) ||
            out_end > static_cast<I>(Tx_size) ||
            static_cast<I>(output.size()) != out_end - out_start) {
            return CHANNEL_AIR_INVALID;
        }
        for (std::size_t k = 0; k < output.size(); ++k) {
            Tj[out_start + static_cast<I>(k)] = output[k].column;
            Tx[out_start + static_cast<I>(k)] = output[k].value;
        }
    }
    return CHANNEL_AIR_OK;
}

#endif
