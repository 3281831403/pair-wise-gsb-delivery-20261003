// Functional testbench for merge_arbiter, driven directly through its
// Verilator C++ model.  Each check maps to one requirement of the spec.
#include <cstdio>
#include <vector>
#include <utility>
#include "Vmerge_arbiter.h"
#include "verilated.h"

static Vmerge_arbiter *dut;
static vluint64_t main_time = 0;
static int failures = 0;

static void check(bool cond, const char *msg) {
    if (!cond) {
        std::printf("FAIL: %s (time %llu)\n", msg,
                    (unsigned long long)main_time);
        ++failures;
    }
}

static void clock_edge() {
    dut->CLK = 0;
    dut->eval();
    ++main_time;
    dut->CLK = 1;
    dut->eval();
}

static void reset_dut() {
    dut->RST = 1;
    dut->enable0 = 1;
    dut->enable1 = 1;
    dut->s0_valid = 0;
    dut->s1_valid = 0;
    dut->m_ready = 0;
    dut->s0_data = 0;
    dut->s1_data = 0;
    clock_edge();
    clock_edge();
    dut->RST = 0;
    clock_edge();
}

// Drive one input beat, waiting until the channel accepts it.
static void send(int ch, unsigned data) {
    if (ch == 0) {
        dut->s0_valid = 1;
        dut->s0_data = data;
        while (dut->s0_ready == 0) {
            clock_edge();
        }
        clock_edge();
        dut->s0_valid = 0;
    } else {
        dut->s1_valid = 1;
        dut->s1_data = data;
        while (dut->s1_ready == 0) {
            clock_edge();
        }
        clock_edge();
        dut->s1_valid = 0;
    }
}

struct Beat {
    int channel;
    unsigned data;
};

// Drive both channels idle while collecting every presented output beat.
static std::vector<Beat> drain(int max_cycles) {
    std::vector<Beat> got;
    dut->m_ready = 1;
    dut->s0_valid = 0;
    dut->s1_valid = 0;
    for (int i = 0; i < max_cycles; ++i) {
        if (dut->m_valid && dut->m_ready) {
            got.push_back({(int)dut->m_channel, (unsigned)dut->m_data});
        }
        clock_edge();
    }
    dut->m_ready = 0;
    return got;
}

int main(int argc, char **argv) {
    Verilated::commandArgs(argc, argv);
    dut = new Vmerge_arbiter;

    // ---- Configuration boundary is visible in readback ----
    reset_dut();
    check(dut->rb_num_channels == 2, "readback boundary must be 2");
    check(dut->rb_pend0 == 0 && dut->rb_pend1 == 0, "no pending after reset");
    check(dut->rb_done0 == 0 && dut->rb_done1 == 0, "no done after reset");

    // ---- Independent legal operation keeps full bandwidth (channel 0) ----
    dut->s0_valid = 1;
    std::vector<Beat> stream0;
    for (unsigned v = 0; v < 20; ++v) {
        dut->s0_data = 1000 + v;
        while (!dut->s0_ready) {
            clock_edge();
        }
        clock_edge();
        if (dut->m_valid && dut->m_ready) {
            stream0.push_back({(int)dut->m_channel, (unsigned)dut->m_data});
        }
    }
    dut->s0_valid = 0;
    std::vector<Beat> a = drain(40);
    a.insert(a.begin(), stream0.begin(), stream0.end());
    check(a.size() == 20, "channel 0 must deliver all 20 beats");
    bool ordered0 = true;
    for (unsigned i = 0; i < a.size(); ++i) {
        if (a[i].channel != 0 || a[i].data != 1000 + i) {
            ordered0 = false;
        }
    }
    check(ordered0, "channel 0 beats keep order, owner and data");
    check(dut->rb_done0 == 1, "channel 0 completion recorded");

    // ---- Clearing one activity never touches the other, and a cleared
    //      record never leaks back onto a later beat ----
    reset_dut();
    dut->m_ready = 0;  // stall the shared output to fill the slots
    send(0, 42);
    send(1, 77);
    clock_edge();
    check(dut->rb_pend0 == 1 && dut->rb_pend1 == 1, "both slots hold records");
    dut->enable0 = 0;  // clear only channel 0
    clock_edge();
    clock_edge();
    check(dut->rb_pend0 == 0, "cleared channel 0 drops its in-flight record");
    check(dut->rb_pend1 == 1, "channel 1 record survives the other clear");
    check(dut->rb_done1 == 0, "channel 1 not marked done before confirmation");
    dut->enable0 = 1;
    std::vector<Beat> b = drain(20);
    bool leaked = false;
    for (const Beat &x : b) {
        if (x.channel == 0 && x.data == 42) {
            leaked = true;
        }
    }
    check(!leaked, "cleared channel 0 value must never reappear");
    bool kept_one = b.size() == 1 && b[0].channel == 1 && b[0].data == 77;
    check(kept_one, "only channel 1's owned record reaches output");

    // ---- A completed channel keeps its done flag across a temporary
    //      disable ----
    reset_dut();
    send(0, 5);
    std::vector<Beat> c = drain(10);
    check(c.size() == 1 && c[0].data == 5, "single legal beat delivered");
    check(dut->rb_done0 == 1, "completion confirmed before disable");
    dut->enable0 = 0;
    clock_edge();
    clock_edge();
    check(dut->rb_done0 == 1, "done survives a temporary disable");
    check(dut->rb_pend0 == 0, "disable still clears in-flight state");
    dut->enable0 = 1;

    // ---- A waiting channel never blocks an independently granted channel,
    //      and same-cycle dual requests get a unique owner ----
    reset_dut();
    dut->m_ready = 0;  // block output, so both channels become waiting
    send(0, 300);
    send(1, 900);
    clock_edge();
    check(dut->rb_pend0 == 1 && dut->rb_pend1 == 1, "both records buffered");
    // Release downstream and capture the interleaved, fully-owned output.
    dut->m_ready = 1;
    std::vector<Beat> d;
    for (int i = 0; i < 20; ++i) {
        if (dut->m_valid) {
            d.push_back({(int)dut->m_channel, (unsigned)dut->m_data});
        }
        clock_edge();
        if ((int)d.size() >= 2) {
            break;
        }
    }
    check(d.size() == 2, "both waiting channels eventually complete");
    check(d[0].channel != d[1].channel, "round-robin alternates ownership");
    check((d[0].data == 300 && d[1].data == 900) ||
              (d[0].data == 900 && d[1].data == 300),
          "each beat keeps its own channel payload");

    // ---- Full single-stream bandwidth: no multi-beat idle bubbles ----
    reset_dut();
    dut->s0_valid = 1;
    dut->s0_data = 7;
    int inputs = 0;
    int outputs = 0;
    dut->m_ready = 1;
    for (int i = 0; i < 60; ++i) {
        if (dut->s0_ready) {
            ++inputs;
        }
        if (dut->m_valid) {
            ++outputs;
        }
        clock_edge();
    }
    dut->s0_valid = 0;
    check(inputs >= 55, "single stream accepts almost every beat");
    check(outputs >= 55, "single stream sustains full output bandwidth");

    // ---- In-flight storage stays bounded regardless of run length ----
    reset_dut();
    dut->m_ready = 0;
    dut->s0_valid = 1;
    dut->s0_data = 11;
    for (int i = 0; i < 30; ++i) {
        clock_edge();
        // Only the one skid slot can fill; ready must then stay low.
        check(dut->rb_pend0 <= 1, "per-channel in-flight state bounded by 1");
    }
    check(dut->s0_ready == 0, "back-pressure asserted once slot is full");
    dut->s0_valid = 0;
    dut->m_ready = 1;
    drain(10);

    delete dut;
    if (failures == 0) {
        std::printf("ALL CHECKS PASSED\n");
        return 0;
    }
    std::printf("%d CHECK(S) FAILED\n", failures);
    return 1;
}
