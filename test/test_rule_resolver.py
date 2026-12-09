import os
import shutil
import subprocess
import unittest
from pathlib import Path

from gateforge.compiler import CompileModuleToString
from gateforge.examples.rule_resolver import (
    GUARD_ALLOW,
    GUARD_DENY,
    GUARD_UNKNOWN,
    STATUS_DEFAULT,
    STATUS_DEFINITE,
    STATUS_UNKNOWN,
    RuleResolver,
)


TOOL_BIN = Path(
    r"F:\GSB\batches\lowlevel-formal-20261209\tools\cad\oss-cad-suite\bin")
WORKSPACE = Path(__file__).parent / "workspace_rule_resolver"


def _bit(value, index):
    return (value >> index) & 1


def golden_resolve(rules, data, collect, width, priority=0):
    """Independent Python reference model of the ternary priority resolver."""
    num_rules = len(rules)
    definite = [False] * num_rules
    unknown = [False] * num_rules
    wild_pending = [False] * num_rules
    unsamp_pending = [False] * num_rules

    for i, (pattern, mask, action, guard) in enumerate(rules):
        has_deciding = False
        all_decide_agree = True
        has_unresolved = False
        has_wild_observed = False
        for b in range(width):
            if _bit(mask, b):
                if _bit(collect, b):
                    has_wild_observed = True
                continue
            if not _bit(collect, b):
                has_unresolved = True
                continue
            has_deciding = True
            if _bit(data, b) != _bit(pattern, b):
                all_decide_agree = False
        # Mutually exclusive: any unsampled deciding bit forces unknown even when every sampled
        # deciding bit agrees.
        definite[i] = has_deciding and all_decide_agree and not has_unresolved
        unknown[i] = has_unresolved and all_decide_agree
        wild_pending[i] = has_wild_observed
        unsamp_pending[i] = has_unresolved

    candidate = [definite[i] or unknown[i] for i in range(num_rules)]

    def higher(j, i):
        return (j < i) if priority == 0 else (j > i)

    blocked = [any(candidate[j] and higher(j, i) for j in range(num_rules) if j != i)
               for i in range(num_rules)]
    first = [candidate[i] and not blocked[i] for i in range(num_rules)]

    win_idx = next((i for i in range(num_rules) if first[i]), 0)
    win_definite = any(first[i] and definite[i] for i in range(num_rules))
    win_action = rules[win_idx][2] if any(candidate) else 0
    win_guard = rules[win_idx][3] if any(candidate) else 0

    same = [i for i in range(num_rules)
            if candidate[i] and rules[i][2] == win_action]
    guard_conflict = (any(not rules[i][3] for i in same)
                      and any(rules[i][3] for i in same))
    hole = not any(candidate)
    shadow = any(blocked[i] and candidate[i] for i in range(num_rules))
    diag_wild = any(wild_pending[i] and candidate[i] for i in range(num_rules))
    diag_unsamp = any(unsamp_pending[i] and candidate[i] for i in range(num_rules))

    if hole:
        return [STATUS_DEFAULT, 0, GUARD_ALLOW, num_rules,
                1, int(shadow), int(diag_wild), int(diag_unsamp), 0]
    if win_definite:
        guard_out = (GUARD_UNKNOWN if guard_conflict
                     else GUARD_DENY if win_guard else GUARD_ALLOW)
        return [STATUS_DEFINITE, win_action, guard_out, win_idx,
                0, int(shadow), int(diag_wild), int(diag_unsamp),
                int(guard_conflict)]
    return [STATUS_UNKNOWN, win_action, GUARD_UNKNOWN, win_idx,
            0, int(shadow), int(diag_wild), int(diag_unsamp), int(guard_conflict)]


class RuleResolverTestBase:
    width = 32
    num_rules = 8

    def setUp(self):
        if WORKSPACE.exists():
            shutil.rmtree(WORKSPACE)
        WORKSPACE.mkdir(parents=True)
        self.module_name = f"RuleResolver{self.width}"
        self.rtl_path = WORKSPACE / f"{self.module_name}.v"
        self.rtl_path.write_text(CompileModuleToString(
            RuleResolver, moduleName=self.module_name,
            moduleKwargs={"data_width": self.width,
                          "num_rules": self.num_rules}))
        self.full = (1 << self.width) - 1
        self.rules = self._build_rules()

    def _build_rules(self):
        full = self.full
        base = [
            (0x00000000, 0x00000000, 0xA0, 0),
            (0x00000001, 0x00000000, 0xA1, 1),
            (0x00000002, full,       0xA2, 0),
            (0x00000003, 0x0000000F, 0xA3, 0),
            (0x0000000A, 0x00000000, 0xA3, 1),
            (self.full, 0x00000000, 0xA5, 0),
            (0x00000010, 0x00000000, 0xA6, 0),
            (0x00000020, 0x00000000, 0xA7, 0),
        ]
        return base[:self.num_rules]

    def _cases(self):
        full = self.full
        cases = [
            (0x00000000, full, 0, 1),
            (0x00000001, full, 0, 2),
            (0x00000003, full, 0, 3),
            (0x0000000A, full, 0, 4),
            (self.full, full, 0, 5),
            (0x00000000, full & ~0x1, 0, 6),
            (0x00000002, 0x00000000, 0, 7),
            (0xDEADBEEF & full, full, 0, 8),
            (0x00000020, full, 1, 9),
        ]
        import random
        rng = random.Random(0xC0FFEE ^ self.width)
        for k in range(60):
            cases.append((rng.getrandbits(self.width), rng.getrandbits(self.width),
                          rng.randrange(2), 100 + k))
        return cases

    def _write_testbench(self, cases):
        width, nr, name = self.width, self.num_rules, self.module_name
        lines = [
            "`timescale 1ns/1ps",
            f"module tb_{name};",
            "  reg clk=0,rst_n=0,in_valid=0,in_priority=0,cfg_we=0,cfg_bank=0,",
            "      cfg_guard=0,cfg_commit=0;",
            f"  reg [{width-1}:0] in_data=0,in_collect=0,cfg_pattern=0,cfg_mask=0;",
            "  reg [7:0] in_tid=0,cfg_action=0; reg [3:0] cfg_idx=0;",
            "  wire out_valid,out_hole,out_shadow,out_wildcard_pending,out_unsampled_pending,",
            "       out_guard_conflict,out_bank;",
            "  wire [1:0] out_status,out_guard; wire [7:0] out_action,out_tid;",
            "  wire [3:0] out_rule_idx;",
            f"  {name} dut(.clk(clk),.rst_n(rst_n),.in_valid(in_valid),.in_priority(in_priority),",
            "   .in_data(in_data),.in_collect(in_collect),.in_tid(in_tid),.cfg_we(cfg_we),",
            "   .cfg_bank(cfg_bank),.cfg_idx(cfg_idx),.cfg_pattern(cfg_pattern),",
            "   .cfg_mask(cfg_mask),.cfg_action(cfg_action),.cfg_guard(cfg_guard),",
            "   .cfg_commit(cfg_commit),.out_valid(out_valid),.out_status(out_status),",
            "   .out_action(out_action),.out_guard(out_guard),.out_rule_idx(out_rule_idx),",
            "   .out_collect(),.out_tid(out_tid),.out_hole(out_hole),.out_shadow(out_shadow),",
            "   .out_wildcard_pending(out_wildcard_pending),",
            "   .out_unsampled_pending(out_unsampled_pending),",
            "   .out_guard_conflict(out_guard_conflict),.out_bank(out_bank));",
            "  always #5 clk=~clk;",
            "  initial begin",
        ]
        for i, (pat, mask, act, guard) in enumerate(self.rules):
            lines.append(
                f"    @(negedge clk); cfg_we=1;cfg_bank=0;cfg_idx={i};"
                f"cfg_pattern={width}'h{pat:x};cfg_mask={width}'h{mask:x};"
                f"cfg_action=8'h{act:x};cfg_guard={guard};")
        lines.append("    @(negedge clk); cfg_we=0; rst_n=1; @(negedge clk);")
        lines.append('    $display("BEGIN_RESULTS");')
        for data, collect, prio, tid in cases:
            lines.append(
                f"    @(negedge clk); in_valid=1;in_priority={prio};"
                f"in_data={width}'h{data:x};in_collect={width}'h{collect:x};in_tid={tid};")
            lines.append("    @(negedge clk);")
            lines.append(
                '    $display("R %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",'
                "out_tid,out_status,out_action,out_guard,out_rule_idx,out_hole,"
                "out_shadow,out_wildcard_pending,out_unsampled_pending,"
                "out_guard_conflict);")
        lines.append("    @(negedge clk); in_valid=0;")
        lines.append('    $display("END_RESULTS"); $finish; end')
        lines.append("endmodule")
        tb_path = WORKSPACE / f"tb_{name}.v"
        tb_path.write_text("\n".join(lines))
        return tb_path

    def test_matches_golden_model(self):
        if not (TOOL_BIN / "iverilog.exe").exists():
            self.skipTest("iverilog not available")
        cases = self._cases()
        tb_path = self._write_testbench(cases)
        vvp_path = WORKSPACE / f"{self.module_name}.vvp"
        subprocess.run([str(TOOL_BIN / "iverilog"), "-g2012", "-o", str(vvp_path),
                        str(self.rtl_path), str(tb_path)], check=True)
        proc = subprocess.run([str(TOOL_BIN / "vvp"), str(vvp_path)], check=True,
                              capture_output=True, text=True)
        block = proc.stdout.split("BEGIN_RESULTS")[1].split("END_RESULTS")[0]
        got = {}
        for line in block.strip().splitlines():
            vals = list(map(int, line.split()[1:]))
            got[vals[0]] = vals[1:]
        for data, collect, prio, tid in cases:
            expected = golden_resolve(self.rules, data, collect, self.width, prio)
            self.assertEqual(got[tid], expected,
                             f"tid={tid} data={data:x} collect={collect:x} prio={prio}")

    def test_compiles_without_warnings(self):
        import io
        from gateforge.compiler import CompileModule
        stream = io.StringIO()
        result = CompileModule(
            RuleResolver, stream, moduleName=self.module_name,
            moduleKwargs={"data_width": self.width, "num_rules": self.num_rules})
        self.assertEqual(result.warnings, [])


class RuleResolver32Test(RuleResolverTestBase, unittest.TestCase):
    width = 32


class RuleResolver64Test(RuleResolverTestBase, unittest.TestCase):
    width = 64


class GuardConflictTest(unittest.TestCase):
    """Same action code with opposite guards among simultaneously-valid first entries."""

    width = 32
    num_rules = 8

    def setUp(self):
        if WORKSPACE.exists():
            shutil.rmtree(WORKSPACE)
        WORKSPACE.mkdir(parents=True)
        self.module_name = "RuleResolver32"
        self.rtl_path = WORKSPACE / f"{self.module_name}.v"
        self.rtl_path.write_text(CompileModuleToString(
            RuleResolver, moduleName=self.module_name,
            moduleKwargs={"data_width": self.width,
                          "num_rules": self.num_rules}))
        self.full = (1 << self.width) - 1

    def test_opposite_guards_force_unknown_protection(self):
        if not (TOOL_BIN / "iverilog.exe").exists():
            self.skipTest("iverilog not available")
        full = self.full
        rules = [
            (0x00000100, full & ~(1 << 8), 0x44, 0),
            (0x00000200, full & ~(1 << 9), 0x44, 1),
        ] + [(full, 0, 0, 0)] * 6
        lines = [
            "`timescale 1ns/1ps",
            "module tb_guard_conflict;",
            "  reg clk=0,rst_n=0,in_valid=0,in_priority=0,cfg_we=0,cfg_bank=0,",
            "      cfg_guard=0,cfg_commit=0;",
            f"  reg [{self.width-1}:0] in_data=0,in_collect=0,cfg_pattern=0,cfg_mask=0;",
            "  reg [7:0] in_tid=0,cfg_action=0; reg [3:0] cfg_idx=0;",
            "  wire out_valid,out_hole,out_shadow,out_wildcard_pending,out_unsampled_pending,"
            "out_guard_conflict,out_bank;",
            "  wire [1:0] out_status,out_guard; wire [7:0] out_action,out_tid; wire [3:0] out_rule_idx;",
            "  RuleResolver32 dut(.clk(clk),.rst_n(rst_n),.in_valid(in_valid),",
            "   .in_priority(in_priority),.in_data(in_data),.in_collect(in_collect),",
            "   .in_tid(in_tid),.cfg_we(cfg_we),.cfg_bank(cfg_bank),.cfg_idx(cfg_idx),",
            "   .cfg_pattern(cfg_pattern),.cfg_mask(cfg_mask),.cfg_action(cfg_action),",
            "   .cfg_guard(cfg_guard),.cfg_commit(cfg_commit),.out_valid(out_valid),",
            "   .out_status(out_status),.out_action(out_action),.out_guard(out_guard),",
            "   .out_rule_idx(out_rule_idx),.out_collect(),.out_tid(out_tid),.out_hole(out_hole),",
            "   .out_shadow(out_shadow),.out_wildcard_pending(out_wildcard_pending),",
            "   .out_unsampled_pending(out_unsampled_pending),",
            "   .out_guard_conflict(out_guard_conflict),.out_bank(out_bank));",
            "  always #5 clk=~clk;",
            "  integer errors=0;",
            "  initial begin",
        ]
        for i, (pat, mask, act, guard) in enumerate(rules):
            lines.append(
                f"    @(negedge clk); cfg_we=1;cfg_bank=0;cfg_idx={i};"
                f"cfg_pattern={self.width}'h{pat:x};cfg_mask={self.width}'h{mask:x};"
                f"cfg_action=8'h{act:x};cfg_guard={guard};")
        lines.append("    @(negedge clk); cfg_we=0; rst_n=1; @(negedge clk);")
        lines.append(
            f"    @(negedge clk); in_valid=1;in_data={self.width}'h300;"
            f"in_collect={self.width}'h{full:x};in_tid=8'h01; @(negedge clk);")
        lines.append("    if (out_status!==2'h0 || out_action!==8'h44 || out_guard!==2'h1 ||"
                     " out_guard_conflict!==1'b1) begin")
        lines.append('      $display("FAIL status=%0d action=%0d guard=%0d conflict=%0d",'
                     "out_status,out_action,out_guard,out_guard_conflict); errors=errors+1; end")
        lines.append('    $display("DONE errors=%0d", errors); if (errors!=0) $fatal(1); $finish;')
        lines.append("  end endmodule")
        tb_path = WORKSPACE / "tb_guard_conflict.v"
        tb_path.write_text("\n".join(lines))
        vvp_path = WORKSPACE / "guard_conflict.vvp"
        subprocess.run([str(TOOL_BIN / "iverilog"), "-g2012", "-o", str(vvp_path),
                        str(self.rtl_path), str(tb_path)], check=True)
        proc = subprocess.run([str(TOOL_BIN / "vvp"), str(vvp_path)], check=True,
                              capture_output=True, text=True)
        self.assertIn("DONE errors=0", proc.stdout)


class TernaryClassificationTest(unittest.TestCase):
    """Default branch, wildcard vs. unsampled source separation, and unknown handling."""

    width = 32
    num_rules = 8

    def setUp(self):
        if WORKSPACE.exists():
            shutil.rmtree(WORKSPACE)
        WORKSPACE.mkdir(parents=True)
        self.module_name = "RuleResolver32"
        self.rtl_path = WORKSPACE / f"{self.module_name}.v"
        self.rtl_path.write_text(CompileModuleToString(
            RuleResolver, moduleName=self.module_name,
            moduleKwargs={"data_width": self.width,
                          "num_rules": self.num_rules}))
        self.full = (1 << self.width) - 1

    def _run(self, rules, data, collect):
        if not (TOOL_BIN / "iverilog.exe").exists():
            self.skipTest("iverilog not available")
        lines = [
            "`timescale 1ns/1ps",
            "module tb_ternary;",
            "  reg clk=0,rst_n=0,in_valid=0,in_priority=0,cfg_we=0,cfg_bank=0,",
            "      cfg_guard=0,cfg_commit=0;",
            f"  reg [{self.width-1}:0] in_data=0,in_collect=0,cfg_pattern=0,cfg_mask=0;",
            "  reg [7:0] in_tid=0,cfg_action=0; reg [3:0] cfg_idx=0;",
            "  wire out_valid,out_hole,out_shadow,out_wildcard_pending,out_unsampled_pending,"
            "out_guard_conflict,out_bank;",
            "  wire [1:0] out_status,out_guard; wire [7:0] out_action,out_tid; wire [3:0] out_rule_idx;",
            "  RuleResolver32 dut(.clk(clk),.rst_n(rst_n),.in_valid(in_valid),",
            "   .in_priority(in_priority),.in_data(in_data),.in_collect(in_collect),",
            "   .in_tid(in_tid),.cfg_we(cfg_we),.cfg_bank(cfg_bank),.cfg_idx(cfg_idx),",
            "   .cfg_pattern(cfg_pattern),.cfg_mask(cfg_mask),.cfg_action(cfg_action),",
            "   .cfg_guard(cfg_guard),.cfg_commit(cfg_commit),.out_valid(out_valid),",
            "   .out_status(out_status),.out_action(out_action),.out_guard(out_guard),",
            "   .out_rule_idx(out_rule_idx),.out_collect(),.out_tid(out_tid),.out_hole(out_hole),",
            "   .out_shadow(out_shadow),.out_wildcard_pending(out_wildcard_pending),",
            "   .out_unsampled_pending(out_unsampled_pending),",
            "   .out_guard_conflict(out_guard_conflict),.out_bank(out_bank));",
            "  always #5 clk=~clk;",
            "  integer errors=0;",
            "  initial begin",
        ]
        for i, (pat, mask, act, guard) in enumerate(rules):
            lines.append(
                f"    @(negedge clk); cfg_we=1;cfg_bank=0;cfg_idx={i};"
                f"cfg_pattern={self.width}'h{pat:x};cfg_mask={self.width}'h{mask:x};"
                f"cfg_action=8'h{act:x};cfg_guard={guard};")
        lines.append("    @(negedge clk); cfg_we=0; rst_n=1; @(negedge clk);")
        lines.append(
            f"    @(negedge clk); in_valid=1;in_data={self.width}'h{data:x};"
            f"in_collect={self.width}'h{collect:x};in_tid=8'h01; @(negedge clk);")
        lines.append('    $display("R %0d %0d %0d %0d %0d %0d",'
                     "out_status,out_guard,out_rule_idx,out_hole,out_wildcard_pending,"
                     "out_unsampled_pending);")
        lines.append("    $finish; end endmodule")
        tb_path = WORKSPACE / "tb_ternary.v"
        tb_path.write_text("\n".join(lines))
        vvp_path = WORKSPACE / "ternary.vvp"
        subprocess.run([str(TOOL_BIN / "iverilog"), "-g2012", "-o", str(vvp_path),
                        str(self.rtl_path), str(tb_path)], check=True)
        proc = subprocess.run([str(TOOL_BIN / "vvp"), str(vvp_path)], check=True,
                              capture_output=True, text=True)
        result_line = next(line for line in proc.stdout.splitlines()
                           if line.startswith("R "))
        return list(map(int, result_line.split()[1:]))

    def test_true_default_branch(self):
        # Every rule mismatches on observed bits -> default, hole flag, sentinel index num_rules.
        rules = [(0x00000001, 0, 0xAA, 0)] + [(self.full, 0, 0, 0)] * 7
        status, guard, rule_idx, hole, wild, unsamp = self._run(
            rules, 0xDEADBEEF & self.full, self.full)
        self.assertEqual(status, STATUS_DEFAULT)
        self.assertEqual(guard, GUARD_ALLOW)
        self.assertEqual(rule_idx, self.num_rules)
        self.assertEqual(hole, 1)

    def test_wildcard_and_unsampled_are_distinct(self):
        # Rule wildcards bit 0 (sampled -> wildcard pending); bit 1 is unsampled (unsampled
        # pending). Both flags must report independently while result stays unknown.
        rules = [(0x00000000, 0x00000001, 0xBB, 0)] + [(self.full, 0, 0, 0)] * 7
        collect = self.full & ~0x2
        status, guard, rule_idx, hole, wild, unsamp = self._run(rules, 0x0, collect)
        self.assertEqual(status, STATUS_UNKNOWN)
        self.assertEqual(guard, GUARD_UNKNOWN)
        self.assertEqual(wild, 1)
        self.assertEqual(unsamp, 1)

    def test_fully_wildcarded_rule_has_no_deciding_bit(self):
        # A rule that wildcards every bit constrains nothing, so it has no deciding bit and cannot
        # prove a definite match; with no other candidate the default branch fires. The wildcard
        # diagnostic only describes viable candidates, so it stays deasserted.
        rules = [(0x00000000, self.full, 0xCC, 0)] + [(self.full, 0, 0, 0)] * 7
        status, guard, rule_idx, hole, wild, unsamp = self._run(
            rules, 0x12345678 & self.full, self.full)
        self.assertEqual(status, STATUS_DEFAULT)
        self.assertEqual(guard, GUARD_ALLOW)
        self.assertEqual(wild, 0)
        self.assertEqual(unsamp, 0)
        self.assertEqual(hole, 1)


if __name__ == "__main__":
    unittest.main()
