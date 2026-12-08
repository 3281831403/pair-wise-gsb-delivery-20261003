(*
  教学练习 1：关于非空列表的短引理。

  这份文件可以被 `coqc` 独立编译，里面只保留正确的证明。
  教学中那条“不成立的推理”以两种“非执行”形态保留在这里：
    1. 下面的块注释（(* ... *)）里展示失败检查的完整脚本；
    2. 字符串常量 suggested_bad_step 里放着同一条命令文本。
  练习工具的词法分析会把它们标记为 comment / string 提及，
  而场景 JSON 驱动的持久 coqtop 会话会把同样的命令真正执行并分类。
*)

Require Import List.
Import ListNotations.
Require Import String.
Require Import Lia.

(* 出现在字符串里的“命令”只是数据：Coq 永远不会执行它。 *)
Definition suggested_bad_step : string := "apply temp_nonempty_decomp.".

(* 真正可用的辅助证据：非空列表可以分解成一个头和一个尾。 *)
Lemma nonempty_decomp {A : Type} (l : list A) (H : l <> []) :
  exists (h : A) (t : list A), l = h :: t.
Proof.
  destruct l as [| h t].
  - contradiction.
  - exists h, t; reflexivity.
Qed.

(*
  阶梯证明里故意展示的错误尝试（仅作教学回看，不会被 coqc 执行）：

  Lemma nonempty_length_pos {A : Type} (l : list A) (H : l <> []) :
    0 < length l.
  Proof.
    intros A l H0.
    simpl.
    (* Coq 接受 simpl：变量 l 没有已知构造子，目标其实不变，
       但只数“成功命令数/目标打印次数”的 Python 统计会误以为推进了。 *)
    assert (temp_nonempty_decomp :
      forall (X : Type) (xs : list X), xs <> [] ->
      exists (h : X) (t : list X), xs = h :: t)
      by (intros X xs Hx; destruct xs as [| h t];
          [ contradiction | exists h, t; reflexivity ]).
    apply temp_nonempty_decomp.
    (* 不成立的推理：辅助引理的结论是 exists ... = ...，
       与目标 0 < length l 无法统一，Coq 在这里报 Error。
       这个失败检查内部临时引入的局部辅助引理 temp_nonempty_decomp
       必须随整组检查一起回滚，之后的可见上下文不能带它。 *)
  *)

Lemma nonempty_length_pos {A : Type} (l : list A) (H : l <> []) :
  0 < List.length l.
Proof.
  (* 正确的那一步：destruct 真正引入辅助证据 h : A 与 t : list A。 *)
  destruct l as [| h t].
  - contradiction.
  - simpl. lia.
Qed.
