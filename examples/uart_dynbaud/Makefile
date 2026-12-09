TARGET=$(shell ls *.py | grep -v test | grep -v parsetab.py)

PYTHON=python3

.PHONY: all
all: test

.PHONY: run
run:
	$(PYTHON) $(TARGET)

.PHONY: test
test:
	$(PYTHON) -m pytest -vv

.PHONY: clean
clean:
	rm -rf *.pyc __pycache__ parsetab.py .cache *.out *.vcd tmp.v
