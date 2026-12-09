// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vtb_wrap.h for the primary calling header

#include "Vtb_wrap__pch.h"

void Vtb_wrap___024root___eval_sample(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_sample\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__ico(const ::VlUnpacked<::QData/*63:0*/, 2> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG
bool Vtb_wrap___024root___trigger_anySet__ico(const ::VlUnpacked<::QData/*63:0*/, 2> &in);

bool Vtb_wrap___024root___eval_ico(Vtb_wrap___024root* vlSelf, ::CData/*0:0*/ firstIteration) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_ico\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Locals
    ::CData/*0:0*/ __VicoExecute;
    // Body
    vlSelfRef.__VicoTriggered[1U] = ((0xfffffffffffffffeULL 
                                      & vlSelfRef.__VicoTriggered[1U]) 
                                     | (::IData)((::IData)(firstIteration)));
    {
        // Body
        // Inlined CFunc: _eval_triggers_vec__ico
        vlSelfRef.__VicoTriggered[0U] = (::QData)((::IData)(
                                                            (((::IData)(
                                                                        ((::IData)(vlSelfRef.__VprimaryPorts.uns_decr) 
                                                                         != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__uns_decr__0))) 
                                                              << 0x00000010U) 
                                                             | ((((((((::IData)(vlSelfRef.__VprimaryPorts.uns_incr) 
                                                                      != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__uns_incr__0)) 
                                                                     << 3U) 
                                                                    | (((::IData)(vlSelfRef.__VprimaryPorts.dyn_decrvalue) 
                                                                        != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__dyn_decrvalue__0)) 
                                                                       << 2U)) 
                                                                   | ((((::IData)(vlSelfRef.__VprimaryPorts.dyn_incrvalue) 
                                                                        != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__dyn_incrvalue__0)) 
                                                                       << 1U) 
                                                                      | ((::IData)(vlSelfRef.__VprimaryPorts.dyn_decr) 
                                                                         != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__dyn_decr__0)))) 
                                                                  << 0x0000000cU) 
                                                                 | ((((((::IData)(vlSelfRef.__VprimaryPorts.dyn_incr) 
                                                                        != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__dyn_incr__0)) 
                                                                       << 3U) 
                                                                      | (((::IData)(vlSelfRef.__VprimaryPorts.wrap_decr) 
                                                                          != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__wrap_decr__0)) 
                                                                         << 2U)) 
                                                                     | ((((::IData)(vlSelfRef.__VprimaryPorts.wrap_incr) 
                                                                          != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__wrap_incr__0)) 
                                                                         << 1U) 
                                                                        | ((::IData)(vlSelfRef.__VprimaryPorts.sat_decr) 
                                                                           != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__sat_decr__0)))) 
                                                                    << 8U)) 
                                                                | (((((((::IData)(vlSelfRef.__VprimaryPorts.sat_incr) 
                                                                        != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__sat_incr__0)) 
                                                                       << 3U) 
                                                                      | ((vlSelfRef.__VprimaryPorts.PWDATA 
                                                                          != vlSelfRef.__Vtrigprevexpr___TOP__PWDATA__0) 
                                                                         << 2U)) 
                                                                     | (((vlSelfRef.__VprimaryPorts.PADDR 
                                                                          != vlSelfRef.__Vtrigprevexpr___TOP__PADDR__0) 
                                                                         << 1U) 
                                                                        | ((::IData)(vlSelfRef.__VprimaryPorts.PWRITE) 
                                                                           != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__PWRITE__0)))) 
                                                                    << 4U) 
                                                                   | (((((::IData)(vlSelfRef.__VprimaryPorts.PENABLE) 
                                                                         != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__PENABLE__0)) 
                                                                        << 3U) 
                                                                       | (((::IData)(vlSelfRef.__VprimaryPorts.PSEL) 
                                                                           != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__PSEL__0)) 
                                                                          << 2U)) 
                                                                      | ((((::IData)(vlSelfRef.__VprimaryPorts.rst) 
                                                                           != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__rst__0)) 
                                                                          << 1U) 
                                                                         | ((::IData)(vlSelfRef.__VprimaryPorts.clk) 
                                                                            != (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__clk__0)))))))));
        vlSelfRef.__Vtrigprevexpr___TOP__clk__0 = vlSelfRef.__VprimaryPorts.clk;
        vlSelfRef.__Vtrigprevexpr___TOP__rst__0 = vlSelfRef.__VprimaryPorts.rst;
        vlSelfRef.__Vtrigprevexpr___TOP__PSEL__0 = vlSelfRef.__VprimaryPorts.PSEL;
        vlSelfRef.__Vtrigprevexpr___TOP__PENABLE__0 
            = vlSelfRef.__VprimaryPorts.PENABLE;
        vlSelfRef.__Vtrigprevexpr___TOP__PWRITE__0 
            = vlSelfRef.__VprimaryPorts.PWRITE;
        vlSelfRef.__Vtrigprevexpr___TOP__PADDR__0 = vlSelfRef.__VprimaryPorts.PADDR;
        vlSelfRef.__Vtrigprevexpr___TOP__PWDATA__0 
            = vlSelfRef.__VprimaryPorts.PWDATA;
        vlSelfRef.__Vtrigprevexpr___TOP__sat_incr__0 
            = vlSelfRef.__VprimaryPorts.sat_incr;
        vlSelfRef.__Vtrigprevexpr___TOP__sat_decr__0 
            = vlSelfRef.__VprimaryPorts.sat_decr;
        vlSelfRef.__Vtrigprevexpr___TOP__wrap_incr__0 
            = vlSelfRef.__VprimaryPorts.wrap_incr;
        vlSelfRef.__Vtrigprevexpr___TOP__wrap_decr__0 
            = vlSelfRef.__VprimaryPorts.wrap_decr;
        vlSelfRef.__Vtrigprevexpr___TOP__dyn_incr__0 
            = vlSelfRef.__VprimaryPorts.dyn_incr;
        vlSelfRef.__Vtrigprevexpr___TOP__dyn_decr__0 
            = vlSelfRef.__VprimaryPorts.dyn_decr;
        vlSelfRef.__Vtrigprevexpr___TOP__dyn_incrvalue__0 
            = vlSelfRef.__VprimaryPorts.dyn_incrvalue;
        vlSelfRef.__Vtrigprevexpr___TOP__dyn_decrvalue__0 
            = vlSelfRef.__VprimaryPorts.dyn_decrvalue;
        vlSelfRef.__Vtrigprevexpr___TOP__uns_incr__0 
            = vlSelfRef.__VprimaryPorts.uns_incr;
        vlSelfRef.__Vtrigprevexpr___TOP__uns_decr__0 
            = vlSelfRef.__VprimaryPorts.uns_decr;
    }
#ifdef VL_DEBUG
    if (VL_UNLIKELY(vlSymsp->_vm_contextp__->debug())) {
        Vtb_wrap___024root___dump_triggers__ico(vlSelfRef.__VicoTriggered, "ico"s);
    }
#endif
    __VicoExecute = Vtb_wrap___024root___trigger_anySet__ico(vlSelfRef.__VicoTriggered);
    if (__VicoExecute) {
        {
            // Body
            // Inlined CFunc: _eval_body__ico
            if ((((0x0000000000000200ULL & vlSelfRef.__VicoTriggered[0U])) != 0ULL)) {
                {
                    // Body
                    // Inlined CFunc: _ico_comb__TOP__0
                    vlSelfRef.__VprimaryPorts.wrap_overflow 
                        = ((::IData)(vlSelfRef.__VprimaryPorts.wrap_incr) 
                           & (7U < (0x0000001fU & ((::IData)(1U) 
                                                   + (::IData)(vlSelfRef.__Vdfg_Regularize_318)))));
                }
            }
            if ((((0x0000000000000400ULL & vlSelfRef.__VicoTriggered[0U])) != 0ULL)) {
                {
                    // Body
                    // Inlined CFunc: _ico_comb__TOP__1
                    vlSelfRef.__VprimaryPorts.wrap_underflow 
                        = ((::IData)(vlSelfRef.__VprimaryPorts.wrap_decr) 
                           & (0x18U > (0x0000001fU 
                                       & ((::IData)(vlSelfRef.__Vdfg_Regularize_318) 
                                          - (::IData)(1U)))));
                }
            }
            if ((((0x0000000000008000ULL & vlSelfRef.__VicoTriggered[0U])) != 0ULL)) {
                {
                    // Body
                    // Inlined CFunc: _ico_comb__TOP__2
                    vlSelfRef.__Vdfg_Regularize_315 
                        = (0x0000000fU & ((::IData)(vlSelfRef.__VprimaryPorts.uns_incr)
                                           ? (((::IData)(1U) 
                                               + (::IData)(vlSelfRef.__Vdfg_Regularize_314)) 
                                              | (- (::IData)(
                                                             (0x0fU 
                                                              < 
                                                              (0x0000001fU 
                                                               & ((::IData)(1U) 
                                                                  + (::IData)(vlSelfRef.__Vdfg_Regularize_314)))))))
                                           : (::IData)(vlSelfRef.__Vdfg_Regularize_314)));
                }
            }
        }
    }
    return (__VicoExecute);
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__act(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG
void Vtb_wrap___024root___trigger_orInto__act_vec_vec(::VlUnpacked<::QData/*63:0*/, 1> &out, const ::VlUnpacked<::QData/*63:0*/, 1> &in);

bool Vtb_wrap___024root___eval_act(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_act\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    {
        // Body
        // Inlined CFunc: _eval_triggers_vec__act
        vlSelfRef.__VactTriggered[0U] = (::QData)((::IData)(
                                                            ((::IData)(vlSelfRef.__VprimaryPorts.clk) 
                                                             & (~ (::IData)(vlSelfRef.__Vtrigprevexpr___TOP__clk__1)))));
        vlSelfRef.__Vtrigprevexpr___TOP__clk__1 = vlSelfRef.__VprimaryPorts.clk;
    }
#ifdef VL_DEBUG
    if (VL_UNLIKELY(vlSymsp->_vm_contextp__->debug())) {
        Vtb_wrap___024root___dump_triggers__act(vlSelfRef.__VactTriggered, "act"s);
    }
#endif
    Vtb_wrap___024root___trigger_orInto__act_vec_vec(vlSelfRef.__VnbaTriggered, vlSelfRef.__VactTriggered);
    return (0U);
}

bool Vtb_wrap___024root___eval_inact(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_inact\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

bool Vtb_wrap___024root___trigger_anySet__act(const ::VlUnpacked<::QData/*63:0*/, 1> &in);
void Vtb_wrap___024root___nba_sequent__TOP__0(Vtb_wrap___024root* vlSelf);
void Vtb_wrap___024root___trigger_clear__act(::VlUnpacked<::QData/*63:0*/, 1> &out);

bool Vtb_wrap___024root___eval_nba(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_nba\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Locals
    ::CData/*0:0*/ __VnbaExecute;
    // Body
    __VnbaExecute = Vtb_wrap___024root___trigger_anySet__act(vlSelfRef.__VnbaTriggered);
    if (__VnbaExecute) {
        {
            // Body
            // Inlined CFunc: _eval_body__nba
            if ((((1ULL & vlSelfRef.__VnbaTriggered[0U])) != 0ULL)) {
                Vtb_wrap___024root___nba_sequent__TOP__0(vlSelf);
            }
        }
        Vtb_wrap___024root___trigger_clear__act(vlSelfRef.__VnbaTriggered);
    }
    return (__VnbaExecute);
}

bool Vtb_wrap___024root___eval_obs(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_obs\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

bool Vtb_wrap___024root___eval_react(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_react\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

void Vtb_wrap___024root___eval_postponed(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_postponed\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

bool Vtb_wrap___024root___trigger_anySet__ico(const ::VlUnpacked<::QData/*63:0*/, 2> &in) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___trigger_anySet__ico\n"); );
    // Locals
    ::IData/*31:0*/ n;
    // Body
    n = 0U;
    do {
        if (in[n]) {
            return (1U);
        }
        n = ((::IData)(1U) + n);
    } while ((2U > n));
    return (0U);
}

bool Vtb_wrap___024root___trigger_anySet__act(const ::VlUnpacked<::QData/*63:0*/, 1> &in) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___trigger_anySet__act\n"); );
    // Locals
    ::IData/*31:0*/ n;
    // Body
    n = 0U;
    do {
        if (in[n]) {
            return (1U);
        }
        n = ((::IData)(1U) + n);
    } while ((1U > n));
    return (0U);
}

void Vtb_wrap___024root___nba_sequent__TOP__0(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___nba_sequent__TOP__0\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Locals
    ::CData/*0:0*/ __Vdly__tb_wrap__DOT__dut__DOT__is_active_0;
    ::CData/*3:0*/ __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__sat__DOT__value_5;
    ::CData/*3:0*/ __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__wrap__DOT__value_6;
    ::CData/*3:0*/ __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__dyn__DOT__value_7;
    // Body
    __Vdly__tb_wrap__DOT__dut__DOT__is_active_0 = 0;
    __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__sat__DOT__value_5 = 0;
    __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__wrap__DOT__value_6 = 0;
    __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__dyn__DOT__value_7 = 0;
    __Vdly__tb_wrap__DOT__dut__DOT__is_active_0 = vlSelfRef.tb_wrap__DOT__dut__DOT__is_active;
    __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__dyn__DOT__value_7 
        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value;
    __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__sat__DOT__value_5 
        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value;
    __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__wrap__DOT__value_6 
        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value;
    if (vlSelfRef.__VprimaryPorts.rst) {
        __Vdly__tb_wrap__DOT__dut__DOT__is_active_0 = 0U;
        __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__dyn__DOT__value_7 = 0U;
        __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__sat__DOT__value_5 = 0U;
        __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__wrap__DOT__value_6 = 0U;
        vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_addr = 0U;
        vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value = 0U;
        vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req = 0U;
        vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr = 0U;
        vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data = 0U;
    } else {
        if (vlSelfRef.tb_wrap__DOT__dut__DOT__is_active) {
            if (((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__readback_done) 
                 | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_ack))) {
                __Vdly__tb_wrap__DOT__dut__DOT__is_active_0 = 0U;
            }
            vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req = 0U;
        } else if (vlSelfRef.__VprimaryPorts.PSEL) {
            __Vdly__tb_wrap__DOT__dut__DOT__is_active_0 = 1U;
            vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req = 1U;
        }
        if (((::IData)(vlSelfRef.__VprimaryPorts.dyn_decr) 
             | ((::IData)(vlSelfRef.__VprimaryPorts.dyn_incr) 
                | (::IData)(vlSelfRef.__Vdfg_Regularize_312)))) {
            __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__dyn__DOT__value_7 
                = (0x0000000fU & ((::IData)(vlSelfRef.__VprimaryPorts.dyn_decr)
                                   ? ((::IData)(vlSelfRef.__Vdfg_Regularize_321) 
                                      - (::IData)(vlSelfRef.__VprimaryPorts.dyn_decrvalue))
                                   : ((::IData)(vlSelfRef.__VprimaryPorts.dyn_incr)
                                       ? ((::IData)(vlSelfRef.__Vdfg_Regularize_321) 
                                          + (::IData)(vlSelfRef.__VprimaryPorts.dyn_incrvalue))
                                       : ((::IData)(vlSelfRef.__Vdfg_Regularize_312)
                                           ? (vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data 
                                              >> 8U)
                                           : (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value)))));
        }
        if (((::IData)(vlSelfRef.__VprimaryPorts.sat_decr) 
             | ((::IData)(vlSelfRef.__VprimaryPorts.sat_incr) 
                | (::IData)(vlSelfRef.__Vdfg_Regularize_312)))) {
            __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__sat__DOT__value_5 
                = (0x0000000fU & ((::IData)(vlSelfRef.__VprimaryPorts.sat_decr)
                                   ? ((0x18U > (0x0000001fU 
                                                & ((::IData)(vlSelfRef.__Vdfg_Regularize_313) 
                                                   - (::IData)(1U))))
                                       ? 8U : ((::IData)(vlSelfRef.__Vdfg_Regularize_313) 
                                               - (::IData)(1U)))
                                   : ((::IData)(vlSelfRef.__VprimaryPorts.sat_incr)
                                       ? ((7U < (0x0000001fU 
                                                 & ((::IData)(1U) 
                                                    + (::IData)(vlSelfRef.__Vdfg_Regularize_313))))
                                           ? 7U : ((::IData)(1U) 
                                                   + (::IData)(vlSelfRef.__Vdfg_Regularize_313)))
                                       : ((::IData)(vlSelfRef.__Vdfg_Regularize_312)
                                           ? vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data
                                           : (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value)))));
        }
        if (((::IData)(vlSelfRef.__VprimaryPorts.wrap_decr) 
             | ((::IData)(vlSelfRef.__VprimaryPorts.wrap_incr) 
                | (::IData)(vlSelfRef.__Vdfg_Regularize_312)))) {
            __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__wrap__DOT__value_6 
                = (0x0000000fU & ((::IData)(vlSelfRef.__VprimaryPorts.wrap_decr)
                                   ? ((::IData)(vlSelfRef.__Vdfg_Regularize_318) 
                                      - (::IData)(1U))
                                   : ((::IData)(vlSelfRef.__VprimaryPorts.wrap_incr)
                                       ? ((::IData)(1U) 
                                          + (::IData)(vlSelfRef.__Vdfg_Regularize_318))
                                       : ((::IData)(vlSelfRef.__Vdfg_Regularize_312)
                                           ? (vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data 
                                              >> 4U)
                                           : (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value)))));
        }
        if ((1U & (~ (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__is_active)))) {
            if (vlSelfRef.__VprimaryPorts.PSEL) {
                vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_addr 
                    = (4U & vlSelfRef.__VprimaryPorts.PADDR);
                vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr 
                    = vlSelfRef.__VprimaryPorts.PWRITE;
                vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data 
                    = vlSelfRef.__VprimaryPorts.PWDATA;
            }
        }
        if (((::IData)(vlSelfRef.__VprimaryPorts.uns_decr) 
             | ((::IData)(vlSelfRef.__VprimaryPorts.uns_incr) 
                | (::IData)(vlSelfRef.__Vdfg_Regularize_312)))) {
            vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value 
                = (0x0000000fU & ((::IData)(vlSelfRef.__VprimaryPorts.uns_decr)
                                   ? (((::IData)(vlSelfRef.__Vdfg_Regularize_315) 
                                       - (::IData)(1U)) 
                                      & (- (::IData)(
                                                     (1U 
                                                      <= (::IData)(vlSelfRef.__Vdfg_Regularize_315)))))
                                   : (::IData)(vlSelfRef.__Vdfg_Regularize_315)));
        }
    }
    vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value 
        = __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__dyn__DOT__value_7;
    vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value 
        = __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__sat__DOT__value_5;
    vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value 
        = __Vdly__tb_wrap__DOT__dut__DOT__field_storage__DOT__r0__DOT__wrap__DOT__value_6;
    vlSelfRef.__VprimaryPorts.dyn_value = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value;
    vlSelfRef.__Vdfg_Regularize_321 = ((0x00000010U 
                                        & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value) 
                                           << 1U)) 
                                       | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value));
    vlSelfRef.__VprimaryPorts.sat_value = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value;
    vlSelfRef.__Vdfg_Regularize_313 = ((0x00000010U 
                                        & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value) 
                                           << 1U)) 
                                       | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value));
    vlSelfRef.__VprimaryPorts.wrap_value = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value;
    vlSelfRef.__Vdfg_Regularize_318 = ((0x00000010U 
                                        & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value) 
                                           << 1U)) 
                                       | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value));
    vlSelfRef.__VprimaryPorts.uns_value = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value;
    vlSelfRef.__VprimaryPorts.PRDATA = ((::IData)((
                                                   (((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value) 
                                                     << 0x0000000cU) 
                                                    | ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value) 
                                                       << 8U)) 
                                                   | (((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value) 
                                                       << 4U) 
                                                      | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value)))) 
                                        & (- (::IData)(
                                                       (0U 
                                                        == (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_addr)))));
    vlSelfRef.tb_wrap__DOT__dut__DOT__readback_done 
        = ((~ (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr)) 
           & (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req));
    vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_ack 
        = ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req) 
           & (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr));
    vlSelfRef.__Vdfg_Regularize_312 = ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr) 
                                       & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req) 
                                          & (0U == (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_addr))));
    vlSelfRef.__VprimaryPorts.sat_incrthreshold = (7U 
                                                   <= (::IData)(vlSelfRef.__Vdfg_Regularize_313));
    vlSelfRef.__VprimaryPorts.sat_decrthreshold = (0x18U 
                                                   >= (::IData)(vlSelfRef.__Vdfg_Regularize_313));
    vlSelfRef.__VprimaryPorts.wrap_overflow = ((::IData)(vlSelfRef.__VprimaryPorts.wrap_incr) 
                                               & (7U 
                                                  < 
                                                  (0x0000001fU 
                                                   & ((::IData)(1U) 
                                                      + (::IData)(vlSelfRef.__Vdfg_Regularize_318)))));
    vlSelfRef.__VprimaryPorts.wrap_underflow = ((::IData)(vlSelfRef.__VprimaryPorts.wrap_decr) 
                                                & (0x18U 
                                                   > 
                                                   (0x0000001fU 
                                                    & ((::IData)(vlSelfRef.__Vdfg_Regularize_318) 
                                                       - (::IData)(1U)))));
    vlSelfRef.tb_wrap__DOT__dut__DOT__is_active = __Vdly__tb_wrap__DOT__dut__DOT__is_active_0;
    vlSelfRef.__VprimaryPorts.PREADY = ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_ack) 
                                        | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__readback_done));
    vlSelfRef.__Vdfg_Regularize_314 = (0x0000000fU 
                                       & ((::IData)(vlSelfRef.__Vdfg_Regularize_312)
                                           ? (vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data 
                                              >> 0x0000000cU)
                                           : (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value)));
    vlSelfRef.__Vdfg_Regularize_315 = (0x0000000fU 
                                       & ((::IData)(vlSelfRef.__VprimaryPorts.uns_incr)
                                           ? (((::IData)(1U) 
                                               + (::IData)(vlSelfRef.__Vdfg_Regularize_314)) 
                                              | (- (::IData)(
                                                             (0x0fU 
                                                              < 
                                                              (0x0000001fU 
                                                               & ((::IData)(1U) 
                                                                  + (::IData)(vlSelfRef.__Vdfg_Regularize_314)))))))
                                           : (::IData)(vlSelfRef.__Vdfg_Regularize_314)));
}

void Vtb_wrap___024root___trigger_orInto__act_vec_vec(::VlUnpacked<::QData/*63:0*/, 1> &out, const ::VlUnpacked<::QData/*63:0*/, 1> &in) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___trigger_orInto__act_vec_vec\n"); );
    // Locals
    ::IData/*31:0*/ n;
    // Body
    n = 0U;
    do {
        out[n] = (out[n] | in[n]);
        n = ((::IData)(1U) + n);
    } while ((0U >= n));
}

void Vtb_wrap___024root___trigger_clear__act(::VlUnpacked<::QData/*63:0*/, 1> &out) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___trigger_clear__act\n"); );
    // Locals
    ::IData/*31:0*/ n;
    // Body
    n = 0U;
    do {
        out[n] = 0ULL;
        n = ((::IData)(1U) + n);
    } while ((1U > n));
}

#ifdef VL_DEBUG
void Vtb_wrap___024root___eval_debug_assertions(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_debug_assertions\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.clk 
                      & 0xfeU)))) {
        Verilated::overWidthError("clk");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.rst 
                      & 0xfeU)))) {
        Verilated::overWidthError("rst");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.PSEL 
                      & 0xfeU)))) {
        Verilated::overWidthError("PSEL");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.PENABLE 
                      & 0xfeU)))) {
        Verilated::overWidthError("PENABLE");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.PWRITE 
                      & 0xfeU)))) {
        Verilated::overWidthError("PWRITE");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.sat_incr 
                      & 0xfeU)))) {
        Verilated::overWidthError("sat_incr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.sat_decr 
                      & 0xfeU)))) {
        Verilated::overWidthError("sat_decr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.wrap_incr 
                      & 0xfeU)))) {
        Verilated::overWidthError("wrap_incr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.wrap_decr 
                      & 0xfeU)))) {
        Verilated::overWidthError("wrap_decr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.dyn_incr 
                      & 0xfeU)))) {
        Verilated::overWidthError("dyn_incr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.dyn_decr 
                      & 0xfeU)))) {
        Verilated::overWidthError("dyn_decr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.dyn_incrvalue 
                      & 0xfcU)))) {
        Verilated::overWidthError("dyn_incrvalue");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.dyn_decrvalue 
                      & 0xfcU)))) {
        Verilated::overWidthError("dyn_decrvalue");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.uns_incr 
                      & 0xfeU)))) {
        Verilated::overWidthError("uns_incr");
    }
    if (VL_UNLIKELY(((vlSelfRef.__VprimaryPorts.uns_decr 
                      & 0xfeU)))) {
        Verilated::overWidthError("uns_decr");
    }
}
#endif  // VL_DEBUG
