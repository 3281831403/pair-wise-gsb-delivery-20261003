from gateforge.dsl import _else, _elseif, _if, always_ff, const, reg, wire


# Output classification encoded on `out_status`.
STATUS_DEFINITE = 0
STATUS_UNKNOWN = 1
STATUS_DEFAULT = 2

# Consumption protection encoded on `out_guard`.
GUARD_ALLOW = 0
GUARD_UNKNOWN = 1
GUARD_DENY = 2


def RuleResolver(data_width: int = 32, num_rules: int = 8, action_width: int = 8,
                 tid_width: int = 8):
    """Ternary priority rule resolver.

    Each rule matches a data word under a wildcard mask. Some data bits may be not sampled on a
    given transaction (``in_valid`` deasserted). A rule therefore has three states:

    * definite match: every sampled, non-wildcard bit agrees,
    * definite mismatch: at least one sampled, non-wildcard bit disagrees,
    * unknown: it does not mismatch, but agreement cannot be proven because the deciding bits are
      either wildcarded by the rule or not sampled by the transaction.

    The first (highest priority) definite match wins. If none is definite but some rule stays
    unknown, the winner and its protection stay explicitly unknown. Only when every rule mismatches
    does the default branch truly fire.
    """

    import math

    # One extra bit so the default branch can encode a "no rule" sentinel equal to num_rules.
    rule_idx_width = max(1, math.ceil(math.log2(num_rules))) + 1
    # Status/guard enumerations need two bits.
    status_width = 2
    guard_width = 2

    # ---- Clock and transaction interface -----------------------------------
    clk = wire("clk").input.port
    rst_n = wire("rst_n").input.port

    in_valid = wire("in_valid").input.port
    in_priority = wire("in_priority").input.port
    in_data = reg("in_data", data_width).input.port
    in_collect = reg("in_collect", data_width).input.port
    in_tid = reg("in_tid", tid_width).input.port

    # ---- Rule table configuration interface --------------------------------
    cfg_we = wire("cfg_we").input.port
    cfg_bank = wire("cfg_bank").input.port
    cfg_idx = reg("cfg_idx", rule_idx_width).input.port
    cfg_pattern = reg("cfg_pattern", data_width).input.port
    cfg_mask = reg("cfg_mask", data_width).input.port
    cfg_action = reg("cfg_action", action_width).input.port
    cfg_guard = wire("cfg_guard").input.port
    cfg_commit = wire("cfg_commit").input.port

    # ---- Registered result interface ---------------------------------------
    out_valid = reg("out_valid").output.port
    out_status = reg("out_status", status_width).output.port
    out_action = reg("out_action", action_width).output.port
    out_guard = reg("out_guard", guard_width).output.port
    out_rule_idx = reg("out_rule_idx", rule_idx_width).output.port
    out_collect = reg("out_collect", data_width).output.port
    out_tid = reg("out_tid", tid_width).output.port

    # Diagnostics.
    out_hole = reg("out_hole").output.port
    out_shadow = reg("out_shadow").output.port
    out_wildcard_pending = reg("out_wildcard_pending").output.port
    out_unsampled_pending = reg("out_unsampled_pending").output.port
    out_guard_conflict = reg("out_guard_conflict").output.port
    out_bank = reg("out_bank").output.port

    # Two rule banks so a new table is built off-line and then atomically selected. A published
    # result lives in the output registers and is therefore unaffected by a later bank switch.
    # Packed 2-D arrays keep every storage element synthesizable and dynamically indexable while
    # remaining plain wires/registers (no unpacked-array toolchain restrictions).
    pat0 = reg("pat0", num_rules, data_width)
    mask0 = reg("mask0", num_rules, data_width)
    act0 = reg("act0", num_rules, action_width)
    guard0 = reg("guard0", num_rules)
    pat1 = reg("pat1", num_rules, data_width)
    mask1 = reg("mask1", num_rules, data_width)
    act1 = reg("act1", num_rules, action_width)
    guard1 = reg("guard1", num_rules)

    active_bank = reg("active_bank")

    # ---- Configuration writes and active bank tracking ---------------------
    with always_ff(clk.posedge):
        with _if(~rst_n):
            active_bank <<= 0
        with _elseif(cfg_commit):
            active_bank <<= ~active_bank

    with always_ff(clk.posedge):
        with _if(cfg_we & ~cfg_bank):
            pat0[cfg_idx] <<= cfg_pattern
            mask0[cfg_idx] <<= cfg_mask
            act0[cfg_idx] <<= cfg_action
            guard0[cfg_idx] <<= cfg_guard

    with always_ff(clk.posedge):
        with _if(cfg_we & cfg_bank):
            pat1[cfg_idx] <<= cfg_pattern
            mask1[cfg_idx] <<= cfg_mask
            act1[cfg_idx] <<= cfg_action
            guard1[cfg_idx] <<= cfg_guard

    # Per-rule active storage, selected combinationally from the committed bank.
    pattern = wire("pattern", num_rules, data_width)
    rule_mask = wire("rule_mask", num_rules, data_width)
    action = wire("action", num_rules, action_width)
    guard = wire("guard", num_rules)

    # Bank mux as ternary continuous assignments, avoiding procedural constant bit-selects.
    for i in range(num_rules):
        pattern[i] <<= active_bank.cond(pat1[i], pat0[i])
        rule_mask[i] <<= active_bank.cond(mask1[i], mask0[i])
        action[i] <<= active_bank.cond(act1[i], act0[i])
        guard[i] <<= active_bank.cond(guard1[i], guard0[i])

    # ---- Ternary per-rule classification -----------------------------------
    # definite[i]:  all observed bits that the rule cares about match.
    # unknown[i]:   no observed cared bit mismatches, but at least one deciding bit is unresolved.
    # A bit is "deciding" when the rule does not wildcard it. It is unresolved when the transaction
    # did not sample it. Wildcarded bits never contribute uncertainty, keeping the two sources
    # (rule wildcard vs. unsampled input) distinguishable in the diagnostics below.
    definite = wire("definite", num_rules)
    unknown = wire("unknown", num_rules)
    rule_wild_pending = wire("rule_wild_pending", num_rules)
    rule_unsamp_pending = wire("rule_unsamp_pending", num_rules)

    for i in range(num_rules):
        cared = wire(f"cared_{i}", data_width)
        observed = wire(f"observed_{i}", data_width)
        agree = wire(f"agree_{i}", data_width)
        deciding = wire(f"deciding_{i}", data_width)
        unresolved = wire(f"unresolved_{i}", data_width)

        cared <<= ~rule_mask[i]
        observed <<= in_collect
        agree <<= ~(in_data ^ pattern[i])
        deciding <<= cared & observed
        unresolved <<= cared & ~observed

        agree_on_decided = (agree & deciding) == deciding
        # The three states are mutually exclusive: a rule is definite only when every deciding bit
        # was sampled and agrees; any unsampled deciding bit forces unknown instead.
        definite[i] <<= agree_on_decided & deciding.reduce_or & ~unresolved.reduce_or
        unknown[i] <<= unresolved.reduce_or & agree_on_decided
        # A rule is a candidate if it is definite or unknown (never a definite mismatch).
        rule_wild_pending[i] <<= (rule_mask[i] & observed).reduce_or
        rule_unsamp_pending[i] <<= unresolved.reduce_or

    candidate = wire("candidate", num_rules)
    candidate <<= definite | unknown

    # ---- Priority resolution ------------------------------------------------
    # Priority mode 0: ascending index (rule 0 highest). Mode 1: descending index (rule N-1
    # highest). `blocked[i]` means a higher-priority candidate exists, so rule i cannot be first.
    blocked = wire("blocked", num_rules)
    first = wire("first", num_rules)

    for i in range(num_rules):
        higher_terms = []
        for j in range(num_rules):
            if j == i:
                continue
            # In ascending mode a smaller index is higher priority; in descending mode a larger
            # index is. A term is active only in the mode for which j outranks i.
            term = candidate[j] & (in_priority if (j > i) else ~in_priority)
            higher_terms.append(term)
        blocked_i = higher_terms[0]
        for term in higher_terms[1:]:
            blocked_i = blocked_i | term
        blocked[i] <<= blocked_i
        first[i] <<= candidate[i] & ~blocked[i]

    any_candidate = wire("any_candidate")
    any_candidate <<= candidate.reduce_or

    # `first` is one-hot: at most one candidate has no higher-priority candidate. That rule is the
    # true first match regardless of whether it is definite or merely unknown, so a lower-priority
    # definite rule can never shadow a higher-priority unknown one.
    win_idx = wire("win_idx", rule_idx_width)
    win_definite = wire("win_definite")

    # One-hot priority encoder expressed with ternary continuous assignments so the select stays
    # data flow (no constant bit-selects inside a procedural block).
    idx_expr = const(0, rule_idx_width)
    def_expr = const(0)
    for i in range(num_rules):
        idx_expr = first[i].cond(const(i, rule_idx_width), idx_expr)
        def_expr = first[i].cond(definite[i], def_expr)
    win_idx <<= idx_expr
    win_definite <<= def_expr

    # ---- Result assembly ----------------------------------------------------
    win_action = wire("win_action", action_width)
    win_guard = wire("win_guard")
    win_action <<= action[win_idx]
    win_guard <<= guard[win_idx]

    # Equivalent-action candidates with opposing guards: several rules that can still become the
    # first match (none proven to mismatch) may share the emitted action code while carrying opposite
    # guards. The receiver only sees one action, so when both protections occur among the
    # action-matching candidates, consumability cannot be decided and the guard is published unknown.
    cand_allow = wire("cand_allow")
    cand_deny = wire("cand_deny")
    allow_terms = []
    deny_terms = []
    for i in range(num_rules):
        same_action = wire(f"same_act_{i}")
        same_action <<= candidate[i] & (action[i] == win_action)
        allow_terms.append(same_action & ~guard[i])
        deny_terms.append(same_action & guard[i])
    cand_allow <<= _reduce_or(allow_terms)
    cand_deny <<= _reduce_or(deny_terms)
    guard_conflict = wire("guard_conflict")
    guard_conflict <<= cand_allow & cand_deny

    # Rule hole: no rule can match any completion (all definite mismatch) -> default really fires.
    hole = wire("hole")
    hole <<= ~any_candidate

    # Shadow: a candidate that can match is hidden behind a higher-priority candidate.
    shadow = wire("shadow")
    shadow <<= _reduce_or([blocked[i] & candidate[i] for i in range(num_rules)])

    diag_wild = wire("diag_wild")
    diag_unsamp = wire("diag_unsamp")
    diag_wild <<= (rule_wild_pending & candidate).reduce_or
    diag_unsamp <<= (rule_unsamp_pending & candidate).reduce_or

    # ---- Output registers ---------------------------------------------------
    with always_ff(clk.posedge):
        with _if(~rst_n):
            out_valid <<= 0
            out_status <<= STATUS_DEFAULT
            out_action <<= 0
            out_guard <<= GUARD_UNKNOWN
            out_rule_idx <<= 0
            out_collect <<= 0
            out_tid <<= 0
            out_hole <<= 0
            out_shadow <<= 0
            out_wildcard_pending <<= 0
            out_unsampled_pending <<= 0
            out_guard_conflict <<= 0
            out_bank <<= 0
        with _elseif(in_valid):
            out_valid <<= 1
            out_collect <<= in_collect
            out_tid <<= in_tid
            out_bank <<= active_bank
            out_hole <<= hole
            out_shadow <<= shadow
            out_wildcard_pending <<= diag_wild
            out_unsampled_pending <<= diag_unsamp
            out_guard_conflict <<= guard_conflict

            with _if(hole):
                # True default branch: every rule mismatches on observed bits.
                out_status <<= STATUS_DEFAULT
                out_action <<= 0
                out_guard <<= GUARD_ALLOW
                out_rule_idx <<= const(num_rules, rule_idx_width)
            with _elseif(win_definite):
                out_status <<= STATUS_DEFINITE
                out_action <<= win_action
                out_rule_idx <<= win_idx
                with _if(guard_conflict):
                    out_guard <<= GUARD_UNKNOWN
                with _elseif(win_guard):
                    out_guard <<= GUARD_DENY
                with _else():
                    out_guard <<= GUARD_ALLOW
            with _else():
                # At least one rule stays unknown; publish the known fields, keep result unknown.
                out_status <<= STATUS_UNKNOWN
                out_action <<= win_action
                out_rule_idx <<= win_idx
                out_guard <<= GUARD_UNKNOWN


def _reduce_or(terms):
    result = terms[0]
    for term in terms[1:]:
        result = result | term
    return result

