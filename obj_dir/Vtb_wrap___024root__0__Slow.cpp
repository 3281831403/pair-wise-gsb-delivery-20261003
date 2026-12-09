// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vtb_wrap.h for the primary calling header

#include "Vtb_wrap__pch.h"

VL_ATTR_COLD void Vtb_wrap___024root___eval_static(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_static\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    vlSelfRef.__Vtrigprevexpr___TOP__clk__0 = vlSelfRef.__VprimaryPorts.clk;
    vlSelfRef.__Vtrigprevexpr___TOP__rst__0 = vlSelfRef.__VprimaryPorts.rst;
    vlSelfRef.__Vtrigprevexpr___TOP__PSEL__0 = vlSelfRef.__VprimaryPorts.PSEL;
    vlSelfRef.__Vtrigprevexpr___TOP__PENABLE__0 = vlSelfRef.__VprimaryPorts.PENABLE;
    vlSelfRef.__Vtrigprevexpr___TOP__PWRITE__0 = vlSelfRef.__VprimaryPorts.PWRITE;
    vlSelfRef.__Vtrigprevexpr___TOP__PADDR__0 = vlSelfRef.__VprimaryPorts.PADDR;
    vlSelfRef.__Vtrigprevexpr___TOP__PWDATA__0 = vlSelfRef.__VprimaryPorts.PWDATA;
    vlSelfRef.__Vtrigprevexpr___TOP__sat_incr__0 = vlSelfRef.__VprimaryPorts.sat_incr;
    vlSelfRef.__Vtrigprevexpr___TOP__sat_decr__0 = vlSelfRef.__VprimaryPorts.sat_decr;
    vlSelfRef.__Vtrigprevexpr___TOP__wrap_incr__0 = vlSelfRef.__VprimaryPorts.wrap_incr;
    vlSelfRef.__Vtrigprevexpr___TOP__wrap_decr__0 = vlSelfRef.__VprimaryPorts.wrap_decr;
    vlSelfRef.__Vtrigprevexpr___TOP__dyn_incr__0 = vlSelfRef.__VprimaryPorts.dyn_incr;
    vlSelfRef.__Vtrigprevexpr___TOP__dyn_decr__0 = vlSelfRef.__VprimaryPorts.dyn_decr;
    vlSelfRef.__Vtrigprevexpr___TOP__dyn_incrvalue__0 
        = vlSelfRef.__VprimaryPorts.dyn_incrvalue;
    vlSelfRef.__Vtrigprevexpr___TOP__dyn_decrvalue__0 
        = vlSelfRef.__VprimaryPorts.dyn_decrvalue;
    vlSelfRef.__Vtrigprevexpr___TOP__uns_incr__0 = vlSelfRef.__VprimaryPorts.uns_incr;
    vlSelfRef.__Vtrigprevexpr___TOP__uns_decr__0 = vlSelfRef.__VprimaryPorts.uns_decr;
    vlSelfRef.__Vtrigprevexpr___TOP__clk__1 = vlSelfRef.__VprimaryPorts.clk;
}

VL_ATTR_COLD void Vtb_wrap___024root___eval_initial(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_initial\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    {
        // Body
        // Inlined CFunc: _eval_initial__TOP
        vlSelfRef.__VprimaryPorts.PSLVERR = 0U;
    }
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG
VL_ATTR_COLD bool Vtb_wrap___024root___trigger_anySet__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &in);

VL_ATTR_COLD bool Vtb_wrap___024root___eval_stl(Vtb_wrap___024root* vlSelf, ::CData/*0:0*/ firstIteration) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_stl\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Locals
    ::CData/*0:0*/ __VstlExecute;
    // Body
    vlSelfRef.__VstlTriggered[0U] = ((0xfffffffffffffffeULL 
                                      & vlSelfRef.__VstlTriggered[0U]) 
                                     | (::IData)((::IData)(firstIteration)));
#ifdef VL_DEBUG
    if (VL_UNLIKELY(vlSymsp->_vm_contextp__->debug())) {
        Vtb_wrap___024root___dump_triggers__stl(vlSelfRef.__VstlTriggered, "stl"s);
    }
#endif
    __VstlExecute = Vtb_wrap___024root___trigger_anySet__stl(vlSelfRef.__VstlTriggered);
    if (__VstlExecute) {
        {
            // Body
            // Inlined CFunc: _eval_body__stl
            if ((((1ULL & vlSelfRef.__VstlTriggered[0U])) != 0ULL)) {
                {
                    // Body
                    // Inlined CFunc: _stl_comb__TOP__0
                    vlSelfRef.__VprimaryPorts.sat_value 
                        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value;
                    vlSelfRef.__VprimaryPorts.wrap_value 
                        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value;
                    vlSelfRef.__VprimaryPorts.dyn_value 
                        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value;
                    vlSelfRef.__VprimaryPorts.uns_value 
                        = vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value;
                    vlSelfRef.__Vdfg_Regularize_321 
                        = ((0x00000010U & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value) 
                                           << 1U)) 
                           | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value));
                    vlSelfRef.__VprimaryPorts.PRDATA 
                        = ((::IData)(((((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value) 
                                        << 0x0000000cU) 
                                       | ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value) 
                                          << 8U)) | 
                                      (((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value) 
                                        << 4U) | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value)))) 
                           & (- (::IData)((0U == (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_addr)))));
                    vlSelfRef.tb_wrap__DOT__dut__DOT__readback_done 
                        = ((~ (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr)) 
                           & (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req));
                    vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_ack 
                        = ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req) 
                           & (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr));
                    vlSelfRef.__Vdfg_Regularize_313 
                        = ((0x00000010U & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value) 
                                           << 1U)) 
                           | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value));
                    vlSelfRef.__Vdfg_Regularize_318 
                        = ((0x00000010U & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value) 
                                           << 1U)) 
                           | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value));
                    vlSelfRef.__Vdfg_Regularize_312 
                        = ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req_is_wr) 
                           & ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_req) 
                              & (0U == (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_addr))));
                    vlSelfRef.__VprimaryPorts.PREADY 
                        = ((::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_ack) 
                           | (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__readback_done));
                    vlSelfRef.__VprimaryPorts.sat_incrthreshold 
                        = (7U <= (::IData)(vlSelfRef.__Vdfg_Regularize_313));
                    vlSelfRef.__VprimaryPorts.sat_decrthreshold 
                        = (0x18U >= (::IData)(vlSelfRef.__Vdfg_Regularize_313));
                    vlSelfRef.__VprimaryPorts.wrap_overflow 
                        = ((::IData)(vlSelfRef.__VprimaryPorts.wrap_incr) 
                           & (7U < (0x0000001fU & ((::IData)(1U) 
                                                   + (::IData)(vlSelfRef.__Vdfg_Regularize_318)))));
                    vlSelfRef.__VprimaryPorts.wrap_underflow 
                        = ((::IData)(vlSelfRef.__VprimaryPorts.wrap_decr) 
                           & (0x18U > (0x0000001fU 
                                       & ((::IData)(vlSelfRef.__Vdfg_Regularize_318) 
                                          - (::IData)(1U)))));
                    vlSelfRef.__Vdfg_Regularize_314 
                        = (0x0000000fU & ((::IData)(vlSelfRef.__Vdfg_Regularize_312)
                                           ? (vlSelfRef.tb_wrap__DOT__dut__DOT__cpuif_wr_data 
                                              >> 0x0000000cU)
                                           : (::IData)(vlSelfRef.tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value)));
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
    return (__VstlExecute);
}

VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__stl(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_dump_triggers__stl\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
#ifdef VL_DEBUG
    Vtb_wrap___024root___dump_triggers__stl(vlSelfRef.__VstlTriggered, "stl"s);
#endif
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__ico(const ::VlUnpacked<::QData/*63:0*/, 2> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG

VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__ico(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_dump_triggers__ico\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
#ifdef VL_DEBUG
    Vtb_wrap___024root___dump_triggers__ico(vlSelfRef.__VicoTriggered, "ico"s);
#endif
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__act(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG

VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__act(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_dump_triggers__act\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
#ifdef VL_DEBUG
    Vtb_wrap___024root___dump_triggers__act(vlSelfRef.__VactTriggered, "act"s);
#endif
}

VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__nba(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_dump_triggers__nba\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
#ifdef VL_DEBUG
    Vtb_wrap___024root___dump_triggers__act(vlSelfRef.__VnbaTriggered, "nba"s);
#endif
}

VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__obs(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_dump_triggers__obs\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__react(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_dump_triggers__react\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vtb_wrap___024root___eval_final(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___eval_final\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___dump_triggers__stl\n"); );
    // Body
    if ((1U & (~ (::IData)(Vtb_wrap___024root___trigger_anySet__stl(triggers))))) {
        VL_DBG_MSGS("         No '" + tag + "' region triggers active\n");
    }
    if ((1U & (::IData)(triggers[0U]))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 0 is active: Internal 'stl' trigger - first iteration\n");
    }
}
#endif  // VL_DEBUG

VL_ATTR_COLD bool Vtb_wrap___024root___trigger_anySet__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &in) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___trigger_anySet__stl\n"); );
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

bool Vtb_wrap___024root___trigger_anySet__ico(const ::VlUnpacked<::QData/*63:0*/, 2> &in);

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__ico(const ::VlUnpacked<::QData/*63:0*/, 2> &triggers, const ::std::string &tag) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___dump_triggers__ico\n"); );
    // Body
    if ((1U & (~ (::IData)(Vtb_wrap___024root___trigger_anySet__ico(triggers))))) {
        VL_DBG_MSGS("         No '" + tag + "' region triggers active\n");
    }
    if ((1U & (::IData)(triggers[0U]))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 0 is active: @( clk)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 1U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 1 is active: @( rst)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 2U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 2 is active: @( PSEL)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 3U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 3 is active: @( PENABLE)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 4U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 4 is active: @( PWRITE)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 5U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 5 is active: @( PADDR)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 6U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 6 is active: @( PWDATA)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 7U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 7 is active: @( sat_incr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 8U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 8 is active: @( sat_decr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 9U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 9 is active: @( wrap_incr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x0000000aU)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 10 is active: @( wrap_decr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x0000000bU)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 11 is active: @( dyn_incr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x0000000cU)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 12 is active: @( dyn_decr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x0000000dU)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 13 is active: @( dyn_incrvalue)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x0000000eU)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 14 is active: @( dyn_decrvalue)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x0000000fU)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 15 is active: @( uns_incr)\n");
    }
    if ((1U & (::IData)((triggers[0U] >> 0x00000010U)))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 16 is active: @( uns_decr)\n");
    }
    if ((1U & (::IData)(triggers[1U]))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 64 is active: Internal 'ico' trigger - first iteration\n");
    }
}
#endif  // VL_DEBUG

bool Vtb_wrap___024root___trigger_anySet__act(const ::VlUnpacked<::QData/*63:0*/, 1> &in);

#ifdef VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___dump_triggers__act(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___dump_triggers__act\n"); );
    // Body
    if ((1U & (~ (::IData)(Vtb_wrap___024root___trigger_anySet__act(triggers))))) {
        VL_DBG_MSGS("         No '" + tag + "' region triggers active\n");
    }
    if ((1U & (::IData)(triggers[0U]))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 0 is active: @(posedge clk)\n");
    }
}
#endif  // VL_DEBUG

VL_ATTR_COLD void Vtb_wrap___024root___ctor_var_reset(Vtb_wrap___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vtb_wrap___024root___ctor_var_reset\n"); );
    Vtb_wrap__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    const uint64_t __VscopeHash = VL_MURMUR64_HASH(vlSelf->vlNamep);
    vlSelf->__VprimaryPorts.clk = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 16707436170211756652ull);
    vlSelf->__VprimaryPorts.rst = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 18209466448985614591ull);
    vlSelf->__VprimaryPorts.PSEL = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 17685751315622262728ull);
    vlSelf->__VprimaryPorts.PENABLE = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 6364962570231820848ull);
    vlSelf->__VprimaryPorts.PWRITE = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 10388158797240793045ull);
    vlSelf->__VprimaryPorts.PADDR = VL_SCOPED_RAND_RESET_I(32, __VscopeHash, 16727257715158853522ull);
    vlSelf->__VprimaryPorts.PWDATA = VL_SCOPED_RAND_RESET_I(32, __VscopeHash, 12540276822117787638ull);
    vlSelf->__VprimaryPorts.PRDATA = VL_SCOPED_RAND_RESET_I(32, __VscopeHash, 7072787470629431107ull);
    vlSelf->__VprimaryPorts.PREADY = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 12458286038956967221ull);
    vlSelf->__VprimaryPorts.PSLVERR = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 13590899758531861749ull);
    vlSelf->__VprimaryPorts.sat_incr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 7886318719778923515ull);
    vlSelf->__VprimaryPorts.sat_decr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 2719396895561770731ull);
    vlSelf->__VprimaryPorts.wrap_incr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 9260832612584069243ull);
    vlSelf->__VprimaryPorts.wrap_decr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 807969486673268152ull);
    vlSelf->__VprimaryPorts.dyn_incr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 3033106344876024692ull);
    vlSelf->__VprimaryPorts.dyn_decr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 9970891908633539896ull);
    vlSelf->__VprimaryPorts.dyn_incrvalue = VL_SCOPED_RAND_RESET_I(2, __VscopeHash, 15581717376071509770ull);
    vlSelf->__VprimaryPorts.dyn_decrvalue = VL_SCOPED_RAND_RESET_I(2, __VscopeHash, 18272446599682379942ull);
    vlSelf->__VprimaryPorts.uns_incr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 11866407200584902481ull);
    vlSelf->__VprimaryPorts.uns_decr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 6922471185402274844ull);
    vlSelf->__VprimaryPorts.sat_value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 6171822950289541500ull);
    vlSelf->__VprimaryPorts.sat_incrthreshold = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 4782520360457003295ull);
    vlSelf->__VprimaryPorts.sat_decrthreshold = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 7118491362197708598ull);
    vlSelf->__VprimaryPorts.wrap_value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 13808065003541790835ull);
    vlSelf->__VprimaryPorts.wrap_overflow = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 11050388183116768572ull);
    vlSelf->__VprimaryPorts.wrap_underflow = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 16062952072085082679ull);
    vlSelf->__VprimaryPorts.dyn_value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 10140801284504402250ull);
    vlSelf->__VprimaryPorts.uns_value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 780830838226326927ull);
    vlSelf->tb_wrap__DOT__dut__DOT__cpuif_req = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 9860674218402081471ull);
    vlSelf->tb_wrap__DOT__dut__DOT__cpuif_req_is_wr = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 1587052828011295814ull);
    vlSelf->tb_wrap__DOT__dut__DOT__cpuif_addr = VL_SCOPED_RAND_RESET_I(3, __VscopeHash, 5126541222385650935ull);
    vlSelf->tb_wrap__DOT__dut__DOT__cpuif_wr_data = VL_SCOPED_RAND_RESET_I(32, __VscopeHash, 18229079204067466838ull);
    vlSelf->tb_wrap__DOT__dut__DOT__cpuif_wr_ack = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 3378717953279816148ull);
    vlSelf->tb_wrap__DOT__dut__DOT__is_active = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 14900805703907460256ull);
    vlSelf->tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 4136525413929139988ull);
    vlSelf->tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 7875452955934154523ull);
    vlSelf->tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 14728285467928533284ull);
    vlSelf->tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value = VL_SCOPED_RAND_RESET_I(4, __VscopeHash, 18383162554854001246ull);
    vlSelf->tb_wrap__DOT__dut__DOT__readback_done = VL_SCOPED_RAND_RESET_I(1, __VscopeHash, 16684341491462708670ull);
    vlSelf->__Vdfg_Regularize_312 = 0;
    vlSelf->__Vdfg_Regularize_313 = 0;
    vlSelf->__Vdfg_Regularize_314 = 0;
    vlSelf->__Vdfg_Regularize_315 = 0;
    vlSelf->__Vdfg_Regularize_318 = 0;
    vlSelf->__Vdfg_Regularize_321 = 0;
    vlSelf->__VstlTriggered[0] = 0;
    VL_UNPACKED_FILL(vlSelf->__VstlTriggered.data(), sizeof(vlSelf->__VstlTriggered[0]), 1);
    vlSelf->__VicoTriggered[0] = 0;
    VL_UNPACKED_FILL(vlSelf->__VicoTriggered.data(), sizeof(vlSelf->__VicoTriggered[0]), 2);
    vlSelf->__Vtrigprevexpr___TOP__clk__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__rst__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__PSEL__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__PENABLE__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__PWRITE__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__PADDR__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__PWDATA__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__sat_incr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__sat_decr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__wrap_incr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__wrap_decr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__dyn_incr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__dyn_decr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__dyn_incrvalue__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__dyn_decrvalue__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__uns_incr__0 = 0;
    vlSelf->__Vtrigprevexpr___TOP__uns_decr__0 = 0;
    vlSelf->__VactTriggered[0] = 0;
    VL_UNPACKED_FILL(vlSelf->__VactTriggered.data(), sizeof(vlSelf->__VactTriggered[0]), 1);
    vlSelf->__Vtrigprevexpr___TOP__clk__1 = 0;
    vlSelf->__VnbaTriggered[0] = 0;
    VL_UNPACKED_FILL(vlSelf->__VnbaTriggered.data(), sizeof(vlSelf->__VnbaTriggered[0]), 1);
}
