SRCDIR ?= $(dir $(realpath $(lastword ${MAKEFILE_LIST})))
SEED ?= 19
RAND_FRAMES ?= 12

all:
	python ${SRCDIR}/run_test.py --seed ${SEED} --rand_frames ${RAND_FRAMES}

.PHONY: all
