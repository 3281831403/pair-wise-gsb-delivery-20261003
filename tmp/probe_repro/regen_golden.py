"""Regenerate expected_verilog golden strings for the fixed-point tests."""
import importlib
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

TARGETS = [
    ("tests/extension/types_/fixed_/add", "types_fixed_add"),
    ("tests/extension/types_/fixed_/mul", "types_fixed_mul"),
    ("tests/extension/thread_/fixed_const", "thread_fixed_const"),
    ("tests/extension/thread_/fixed_read", "thread_fixed_read"),
    ("tests/extension/thread_/fixed_tmp_variable",
     "thread_fixed_tmp_variable"),
]


def main():
    import veriloggen
    for dirpath, module_name in TARGETS:
        full = os.path.join(ROOT, dirpath)
        sys.path.insert(0, full)
        mod = importlib.import_module(module_name)
        veriloggen.reset()
        test_module = mod.mkTest()
        code = test_module.to_verilog()

        test_path = os.path.join(full, "test_%s.py" % module_name)
        with open(test_path, "r", encoding="utf-8") as f:
            text = f.read()

        start = text.index('expected_verilog = """') + len('expected_verilog = """')
        end = text.index('"""', start)
        new_text = text[:start] + code + text[end:]
        with open(test_path, "w", encoding="utf-8") as f:
            f.write(new_text)
        print("regenerated", test_path)


if __name__ == "__main__":
    main()
