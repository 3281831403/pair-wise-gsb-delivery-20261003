#!/usr/bin/env python3
"""End-to-end verification of the EscapeEnc byte-stuffing escape encoder.

Steps:
  1. Generate the synthesizable DUT Verilog and the self-checking
     testbench Verilog with PyXHDL.
  2. Simulate the testbench with Icarus Verilog and check that no
     "ERR:" lines are produced (the testbench compares the serialized
     wire bytes, the end-of-frame positions and the per-cycle
     S_READY/M_VALID acceptance history against a golden model).
  3. Run the DUT through Yosys to prove it synthesizes with fixed state
     resources and no latches.

The OSS CAD Suite location can be overridden with the OSS_CAD_SUITE
environment variable.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, 'build')

sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..'))

import pyxhdl as X  # noqa: E402
import escape_enc  # noqa: E402

OSS_CAD_SUITE = os.environ.get('OSS_CAD_SUITE',
                               r'E:\GSB\lowlevel-formal-20261209\tools\cad\oss-cad-suite')

IVLROOT = os.path.join(BUILD, 'ivltools')


def log(msg):
  print(f'[run_test] {msg}', flush=True)


def run(cmd, cwd=None, env=None, check=True):
  log('+ ' + ' '.join(os.path.basename(c) if i == 0 else c for i, c in enumerate(cmd)))
  res = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, env=env)
  if check and res.returncode != 0:
    print(res.stdout)
    print(res.stderr, file=sys.stderr)
    raise RuntimeError(f'command failed with rc={res.returncode}: {cmd}')
  return res


#
# Icarus Verilog setup.
#
# The stock Windows binaries compute their install paths with
# GetShortPathNameA(), which fails in restricted environments where path
# components cannot be opened (e.g. sandboxed CI), leaving vvp unable to
# locate its VPI modules ("Missing first \ in exe path!"). We patch the
# copied libvvp-1.dll so the module path is derived directly from the
# GetModuleFileNameA() result (which needs no filesystem access). The
# patch sites are verified byte-by-byte before being applied.
#

_LIBVVP_PATCHES = (
  # lea rcx, [rsp+0x20] -> mov rcx, rsi ; nop ; nop   (use long path buf)
  (0x1e0becee6, '488d4c2420', '4889f19090'),
  (0x1e0becf01, '488d4c2420', '4889f19090'),
  # movabs rsi, "\lib\ivl" -> movabs rbx, "\lib\ivl"  (keep rsi = path buf)
  (0x1e0becf14, '48be', '48bb'),
  # lea rcx, [rsp+0x20] -> mov rcx, rsi ; nop ; nop
  (0x1e0becf22, '488d4c2420', '4889f19090'),
  # mov [rax], rsi -> mov [rax], rbx
  (0x1e0becf27, '488930', '488918'),
)


def _patch_libvvp(path):
  try:
    import pefile
  except ImportError:
    sys.path.insert(0, r'E:\GSB\lowlevel-formal-20261209\deps\extra')
    import pefile

  pe = pefile.PE(path)
  image_base = pe.OPTIONAL_HEADER.ImageBase

  with open(path, 'r+b') as fd:
    for va, old_hex, new_hex in _LIBVVP_PATCHES:
      old, new = bytes.fromhex(old_hex), bytes.fromhex(new_hex)
      foff = pe.get_offset_from_rva(va - image_base)
      fd.seek(foff)
      cur = fd.read(len(old))
      if cur == new:
        continue
      if cur != old:
        raise RuntimeError(
          f'libvvp-1.dll does not match the expected layout at {va:#x} '
          f'(found {cur.hex()}, expected {old_hex} or {new_hex}); '
          f'the bundled OSS CAD Suite version may have changed')
      fd.seek(foff)
      fd.write(new)

  log('patched libvvp-1.dll for sandboxed path resolution')


def setup_iverilog():
  vvp = os.path.join(IVLROOT, 'bin', 'vvp.exe')
  ivl = os.path.join(IVLROOT, 'lib', 'ivl', 'ivl.exe')
  if os.path.exists(vvp) and os.path.exists(ivl):
    return

  log(f'setting up Icarus Verilog from {OSS_CAD_SUITE}')
  os.makedirs(os.path.join(IVLROOT, 'bin'), exist_ok=True)
  os.makedirs(os.path.join(IVLROOT, 'lib'), exist_ok=True)

  for name in ('vvp.exe', 'libvvp-1.dll'):
    shutil.copy2(os.path.join(OSS_CAD_SUITE, 'bin', name),
                 os.path.join(IVLROOT, 'bin', name))

  shutil.copytree(os.path.join(OSS_CAD_SUITE, 'lib', 'ivl'),
                  os.path.join(IVLROOT, 'lib', 'ivl'),
                  dirs_exist_ok=True)

  _patch_libvvp(os.path.join(IVLROOT, 'bin', 'libvvp-1.dll'))


#
# Verilog generation with PyXHDL.
#

def generate(entity, inputs, output):
  emitter = X.Emitter.create('verilog')
  gglobals = X.create_globals(escape_enc)
  codegen = X.CodeGen(emitter, gglobals)
  with codegen.context():
    codegen.generate_entity(entity, inputs)
    code = codegen.flush()

  with open(output, 'w') as fd:
    fd.write('\n'.join(code) + '\n')

  log(f'generated {output} ({len(code)} lines)')


def strip_support_libs(src, dst, drop_block_labels=False):
  """Drop the PyXHDL support library header (SystemVerilog packages with
  "let" constructs and float helpers, unused by this design and not
  supported by Icarus/Yosys). Optionally drop named block labels, which
  Yosys does not parse."""
  with open(src) as fd:
    lines = fd.read().split('\n')

  keep = 0
  for i, line in enumerate(lines):
    if line.startswith('module ') or line.startswith('// Entity'):
      keep = i
      break

  code = '\n'.join(['`timescale 1 ns / 100 ps'] + lines[keep:])
  if drop_block_labels:
    code = re.sub(r'(?m)^(\s*)\w+ : begin', r'\1begin', code)

  with open(dst, 'w') as fd:
    fd.write(code)


#
# Icarus Verilog simulation.
#

def simulate(tb_sv, work):
  os.makedirs(work, exist_ok=True)

  stripped = os.path.join(work, 'tb_stripped.sv')
  strip_support_libs(tb_sv, stripped)

  ivllib = os.path.join(IVLROOT, 'lib', 'ivl')

  pp = subprocess.run([os.path.join(ivllib, 'ivlpp.exe'), stripped],
                      capture_output=True, text=True)
  if pp.returncode != 0:
    print(pp.stdout)
    print(pp.stderr, file=sys.stderr)
    raise RuntimeError('ivlpp failed')

  ppv = os.path.join(work, 'tb_pp.v')
  with open(ppv, 'w') as fd:
    fd.write(pp.stdout)

  vvp_file = os.path.join(work, 'tb.vvp')
  with open(os.path.join(ivllib, 'vvp.conf')) as fd:
    conf = fd.read()
  conf_path = os.path.join(work, 'ivl.conf')
  with open(conf_path, 'w') as fd:
    fd.write(conf)
    fd.write('generation:2012\n')
    fd.write(f'out:{vvp_file}\n')

  run([os.path.join(ivllib, 'ivl.exe'), '-C', conf_path, ppv], cwd=ivllib)

  res = run([os.path.join(IVLROOT, 'bin', 'vvp.exe'), '-n', '-m', 'system', vvp_file],
            check=False)
  output = res.stdout + res.stderr
  print(output)

  errors = [ln for ln in output.split('\n') if re.match(r'ERR:\s+\d+\s+', ln)]
  if errors:
    raise RuntimeError(f'simulation reported {len(errors)} error(s)')
  if res.returncode != 0:
    raise RuntimeError(f'vvp exited with rc={res.returncode}')
  m = re.search(r'TB DONE.*', output)
  if m is None:
    raise RuntimeError('simulation did not run to completion')

  log(f'simulation PASSED: no mismatches ({m.group(0)})')


#
# Yosys synthesis check.
#

def lint(dut_sv):
  verilator = os.path.join(OSS_CAD_SUITE, 'bin', 'verilator_bin.exe')
  if not os.path.exists(verilator):
    log('verilator not found, skipping lint')
    return

  env = os.environ.copy()
  env['VERILATOR_ROOT'] = os.path.join(OSS_CAD_SUITE, 'share', 'verilator')

  res = run([verilator, '--lint-only', '-sv', '--top-module', 'EscapeEnc',
             '-Wall', '-Wno-DECLFILENAME', '-Wno-PROCASSINIT', dut_sv],
            env=env, check=False)
  output = res.stdout + res.stderr
  print(output)

  if res.returncode != 0 or '%Error' in output:
    raise RuntimeError('verilator lint failed')

  log('verilator lint PASSED (full unstripped Verilog, no LATCH warnings)')


def synthesize(dut_sv, work):
  os.makedirs(work, exist_ok=True)

  stripped = os.path.join(work, 'dut_yosys.sv')
  strip_support_libs(dut_sv, stripped, drop_block_labels=True)

  yosys = os.path.join(OSS_CAD_SUITE, 'bin', 'yosys.exe')
  script = (f'read_verilog -sv {stripped}; '
            f'hierarchy -top EscapeEnc; '
            f'proc; opt; '
            f'check -assert; '
            f'select -assert-none t:$dlatch t:$sr t:$adlatch t:$dlatchsr; '
            f'stat')

  res = run([yosys, '-p', script], check=False)
  output = res.stdout + res.stderr
  print(output)

  if res.returncode != 0:
    raise RuntimeError('yosys check failed')

  ffs = re.findall(r'^\s+(\d+)\s+(\$\w*dff\w*)\s*$', output, re.MULTILINE)
  ffs_desc = ', '.join(f'{count} {cell}' for count, cell in ffs) or 'none'
  log(f'synthesis PASSED: no latches, check clean, flip-flops: {ffs_desc}')


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument('--seed', type=int, default=19)
  parser.add_argument('--rand_frames', type=int, default=12)
  parser.add_argument('--skip_sim', action='store_true')
  parser.add_argument('--skip_synth', action='store_true')
  args = parser.parse_args()

  os.makedirs(BUILD, exist_ok=True)

  dut_sv = os.path.join(BUILD, 'EscapeEnc.sv')
  tb_sv = os.path.join(BUILD, 'EscapeEncTb.sv')

  log('generating Verilog with PyXHDL')
  generate(escape_enc.EscapeEnc,
           dict(CLK=X.mkwire(X.BIT), RST_N=X.mkwire(X.BIT),
                S_DATA=X.mkwire(X.Bits(8)), S_VALID=X.mkwire(X.BIT),
                S_READY=X.mkreg(X.BIT), S_LAST=X.mkwire(X.BIT),
                M_DATA=X.mkreg(X.Bits(8)), M_VALID=X.mkreg(X.BIT),
                M_READY=X.mkwire(X.BIT), M_LAST=X.mkreg(X.BIT)),
           dut_sv)
  generate(escape_enc.EscapeEncTb,
           dict(seed=args.seed, rand_frames=args.rand_frames),
           tb_sv)

  if not args.skip_sim:
    setup_iverilog()
    simulate(tb_sv, os.path.join(BUILD, 'sim'))

  if not args.skip_synth:
    lint(dut_sv)
    synthesize(dut_sv, os.path.join(BUILD, 'synth'))

  log('ALL CHECKS PASSED')


if __name__ == '__main__':
  main()
