Signed, width-aware field comparator with a one-entry skid buffer
==================================================================

Files
-----
FieldComparator.py    synthesizable MyHDL design under test
test_FieldComparator.py behavioral + golden-model test suite (pytest)
convert_check.py      converts the design to Verilog for inspection

What it does
------------
The design compares a narrow, locally defined signed bit field against a
wider signed reference.  The narrow field is sign extended to the reference
width before any comparison, so a genuinely negative sample (for example a
4-bit 0b1111 = -1) is reported as smaller than a zero reference instead of
being mistaken for a large positive value.

Key properties exercised by the tests
-------------------------------------
* correct two's-complement sign extension for every supported width,
  including 1-bit fields;
* equal / less / greater flags and a saturated field-minus-reference output
  whose extra quantization error is zero for representable results and which
  clamps to the nearest rail otherwise (within one LSB);
* explicit empty / has-zero / overflow status so that "no input yet" is
  distinguishable from "a value of zero was obtained";
* valid/ready handshaking through a single skid register: rejected inputs
  keep their place, later legal data still completes, and the amount of
  state does not grow with how long the consumer waits;
* ordinary equal-width mode sustains one item per clock cycle with exact
  boundary comparisons.

The generated Verilog uses only clocked storage plus combinational blocks
with default assignments, so the design is free of inferred latches and the
state footprint is fixed.

Run
---
    python -m pytest example/fieldcmp/test_FieldComparator.py -q
    python example/fieldcmp/convert_check.py
