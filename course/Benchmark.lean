import ConcatenatedRecords

namespace CourseRecords.Benchmark

open CourseRecords

def recordCount : Nat := 200

def makeLeft (k : Nat) : Segment Nat 2 :=
  Segment.ofList [k % 10, 7]

def makeRight (k : Nat) : Segment Nat 2 :=
  Segment.ofList [7, (k + 1) % 10]

def expectedClassification (k position : Nat) : Classification Nat :=
  match position with
  | 0 => .left 0 (k % 10)
  | 1 => .left 1 7
  | 2 => .right 0 7
  | 3 => .right 1 ((k + 1) % 10)
  | _ => .outOfBounds position 4

def classificationCorrect (k position : Nat) : Bool :=
  classify (makeLeft k) (makeRight k) position ==
    expectedClassification k position

def candidateIsolationCorrect (k : Nat) : Bool :=
  match checkCandidate (Sample.ofList [k % 10, 7]) 2,
      checkCandidate (Sample.ofList [k % 10]) 2 with
  | .ok _, .error _ => true
  | _, _ => false

def runChecks (k : Nat) : Bool :=
  (List.range 6).all (classificationCorrect k) &&
    candidateIsolationCorrect k

def failures : Nat :=
  ((List.range recordCount).filter fun k => !runChecks k).length

def main : IO Unit := do
  let start ← IO.monoNanosNow
  let totalChecks := recordCount * 6
  if failures == 0 then
    let finish ← IO.monoNanosNow
    let elapsedNs := finish - start
    let elapsedMs : Float := Float.ofNat elapsedNs / 1000000.0
    IO.println s!"records={recordCount} position-checks={totalChecks} candidate-checks={recordCount} failures=0 processing_ms={elapsedMs}"
  else
    IO.eprintln s!"benchmark failed: {failures} records"
    throw (IO.Error.userError "course record benchmark failed")

end CourseRecords.Benchmark

def main : IO Unit := CourseRecords.Benchmark.main
