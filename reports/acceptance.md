# Coq Stepwatch Acceptance Report

runs per version: 4 (after 1 warm-up compile)

## Before/after, aligned by declaration
```
step                                                      status   before median  after median   speed-up   peak MB
--------------------------------------------------------------------------------------------------------------------------
Fixpoint ack (m : nat) : nat -> nat :=                     measured 0.002s         0.004s         0.38x      345.1
Definition warm_pipeline := Eval vm_compute in ack 3 8.    measured 0.072s         0.081s         0.89x      345.1
Lemma control_reflexivity (n : nat) : n = n.               measured 0.001s         0.001s         2.00x      345.1
Lemma control_reflexivity (n : nat) : n = n. :: Proof.     measured 0.000s         0.000s         -          345.1
Lemma control_reflexivity (n : nat) : n = n...[+4 chars]   measured 0.000s         0.001s         0.00x      345.1
Lemma control_reflexivity (n : nat) : n = n. :: Qed.       measured 0.000s         0.000s         -          345.1
Lemma control_easy : 1 + 1 = 2.                            measured 0.001s         0.000s         -          345.1
Lemma control_easy : 1 + 1 = 2. :: Proof.                  measured 0.000s         0.000s         -          345.1
Lemma control_easy : 1 + 1 = 2. :: easy.                   measured 0.000s         0.000s         -          345.1
Lemma control_easy : 1 + 1 = 2. :: Qed.                    measured 0.001s         0.001s         1.00x      345.1
Lemma ack_big_value : ack 3 11 = 16381.                    measured 0.000s         0.000s         -          345.1
Lemma ack_big_value : ack 3 11 = 16381. :: Proof.          measured 0.000s         0.000s         -          345.1
Lemma ack_big_value : ack 3 11 = 16381. :: vm_compute.     measured 2.950s         absent         -          345.1
Lemma ack_big_value : ack 3 11 = 16381. :: reflexivity.    measured 0.028s         absent         -          345.1
Lemma ack_big_value : ack 3 11 = 16381. :: Qed.            measured 2.827s         0.000s         -          345.1
Lemma ack_3_11_value : ack 3 11 = 16381.                   measured absent         0.000s         -          344.0
Lemma ack_3_11_value : ack 3 11 = 16381. :: Proof.         measured absent         0.000s         -          344.0
Lemma ack_3_11_value : ack 3 11 = 16381. :: vm_compute.    measured absent         3.011s         -          344.0
Lemma ack_3_11_value : ack 3 11 = 16381. :: reflexivity.   measured absent         0.028s         -          344.0
Lemma ack_3_11_value : ack 3 11 = 16381. :: Qed.           measured absent         2.901s         -          344.0
Lemma ack_big_value : ack 3 11 = 16381. :: ...[+8 chars]   measured absent         0.000s         -          344.0
```

## Dominant step after warm-up
line 30 `vm_compute.` median wall time is reported per sentence above.

## Unclosed (syntactically legal, never closed)
```
# run closed=False returncode=1 steps=3
idx  line  status    wall(s)   peak MB   declaration
------------------------------------------------------------------------------------------
0    3     measured    0.001    107.2   Lemma unfinished_true : True.
1    4     measured    0.000    107.2   Proof.
2    5     failed      0.000    107.2   exact I.
      note: proof opened but never closed (no Qed/Defined)
```

## Waiting vs measured (prefix step)
```
# run closed=False returncode=0 steps=15
idx  line  status    wall(s)   peak MB   declaration
------------------------------------------------------------------------------------------
0    3     measured    0.003    178.2   Fixpoint ack (m : nat) : nat -> nat :=
1    16    measured    0.071    178.2   Definition warm_pipeline := Eval vm_compute in ack 3 8.
2    18    measured    0.000    178.2   Lemma control_reflexivity (n : nat) : n = n.
3    19    measured    0.000    178.2   Proof.
4    20    measured    0.001    178.2   reflexivity.
5    21    measured    0.001    178.2   Qed.
6    23    waiting  -         -         Lemma control_easy : 1 + 1 = 2.
7    24    waiting  -         -         Proof.
8    25    waiting  -         -         easy.
9    26    waiting  -         -         Qed.
10   28    waiting  -         -         Lemma ack_big_value : ack 3 11 = 16381.
11   29    waiting  -         -         Proof.
12   30    waiting  -         -         vm_compute.
13   31    waiting  -         -         reflexivity.
14   32    waiting  -         -         Qed.
```

## Prefix-length lemma independent checks
- prefix_length.v: PASS
- check_empty.v: PASS
- check_overshoot.v: PASS
- check_general.v: PASS
