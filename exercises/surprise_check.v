(*
  教学练习 2：一份“原本期望失败”的检查忽然成功。

  这份文件同样可以被 `coqc` 独立编译。场景清单 exercises/scenarios/surprise_check.json
  把下面这条检查标注为 expect = "fail"（教学上的负面检查），但在真实 Coq 8.20
  里目标已经是 cons 形状，命令会被接受并推进目标。练习工具的正确行为是：
  判定为 unexpected_success，清楚地拒绝整条检查命令，用 Undo 回滚，
  并核对原目标与检查前完全一致。

  注释里保留了那条被标注为“应当失败”的命令文本；它在注释中不是被执行的命令。
*)

Require Import List.
Import ListNotations.
Require Import String.
Require Import Lia.

Definition surprise_check_note : string :=
  "expected-to-fail probe: apply cons_length_pos.".

(* 局部辅助引理：cons 形状的自然数列表长度严格为正。 *)
Lemma cons_length_pos (x : nat) (t : list nat) :
  0 < List.length (x :: t).
Proof.
  simpl. lia.
Qed.

(*
  练习清单中的负面检查（仅注释，不参与编译）：

      apply cons_length_pos.

  作者原以为目标仍是变量列表 l : list nat，apply 无法统一；
  而本练习的目标被固定为 0 < length (a :: rest)，
  于是同一条命令在真实 Coq 中成功并关闭目标 —— 这就是“忽然成功”。
*)

Lemma surprise_cons_length (a : nat) (rest : list nat) :
  0 < List.length (a :: rest).
Proof.
  (* 规范的正确证明：cons 形状可直接使用辅助引理。 *)
  apply cons_length_pos.
Qed.
