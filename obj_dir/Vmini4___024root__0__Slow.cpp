// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vmini4.h for the primary calling header

#include "Vmini4__pch.h"

VL_ATTR_COLD void Vmini4___024root___eval_static(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_static\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vmini4___024root___eval_initial(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_initial\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    {
        // Body
        // Inlined CFunc: _eval_initial__TOP
        VL_WRITEF_NX("cur=0 result=31 next_c=15 (expect 15)\n",0);
    }
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vmini4___024root___dump_triggers__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG

VL_ATTR_COLD bool Vmini4___024root___eval_stl(Vmini4___024root* vlSelf, ::CData/*0:0*/ firstIteration) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_stl\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    vlSelfRef.__VstlTriggered[0U] = ((0xfffffffffffffffeULL 
                                      & vlSelfRef.__VstlTriggered[0U]) 
                                     | (::IData)((::IData)(firstIteration)));
#ifdef VL_DEBUG
    if (VL_UNLIKELY(vlSymsp->_vm_contextp__->debug())) {
        Vmini4___024root___dump_triggers__stl(vlSelfRef.__VstlTriggered, "stl"s);
    }
#endif
    return (0U);
}

VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__stl(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_dump_triggers__stl\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
#ifdef VL_DEBUG
    Vmini4___024root___dump_triggers__stl(vlSelfRef.__VstlTriggered, "stl"s);
#endif
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vmini4___024root___dump_triggers__ico(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG

VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__ico(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_dump_triggers__ico\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
#ifdef VL_DEBUG
    Vmini4___024root___dump_triggers__ico(vlSelfRef.__VicoTriggered, "ico"s);
#endif
}

VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__act(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_dump_triggers__act\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__nba(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_dump_triggers__nba\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__obs(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_dump_triggers__obs\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__react(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_dump_triggers__react\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD void Vmini4___024root___eval_final(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_final\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

VL_ATTR_COLD bool Vmini4___024root___trigger_anySet__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &in);

#ifdef VL_DEBUG
VL_ATTR_COLD void Vmini4___024root___dump_triggers__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___dump_triggers__stl\n"); );
    // Body
    if ((1U & (~ (::IData)(Vmini4___024root___trigger_anySet__stl(triggers))))) {
        VL_DBG_MSGS("         No '" + tag + "' region triggers active\n");
    }
    if ((1U & (::IData)(triggers[0U]))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 0 is active: Internal 'stl' trigger - first iteration\n");
    }
}
#endif  // VL_DEBUG

VL_ATTR_COLD bool Vmini4___024root___trigger_anySet__stl(const ::VlUnpacked<::QData/*63:0*/, 1> &in) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___trigger_anySet__stl\n"); );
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

bool Vmini4___024root___trigger_anySet__ico(const ::VlUnpacked<::QData/*63:0*/, 1> &in);

#ifdef VL_DEBUG
VL_ATTR_COLD void Vmini4___024root___dump_triggers__ico(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___dump_triggers__ico\n"); );
    // Body
    if ((1U & (~ (::IData)(Vmini4___024root___trigger_anySet__ico(triggers))))) {
        VL_DBG_MSGS("         No '" + tag + "' region triggers active\n");
    }
    if ((1U & (::IData)(triggers[0U]))) {
        VL_DBG_MSGS("         '" + tag + "' region trigger index 0 is active: Internal 'ico' trigger - first iteration\n");
    }
}
#endif  // VL_DEBUG

VL_ATTR_COLD void Vmini4___024root___ctor_var_reset(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___ctor_var_reset\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    vlSelf->__VstlTriggered[0] = 0;
    VL_UNPACKED_FILL(vlSelf->__VstlTriggered.data(), sizeof(vlSelf->__VstlTriggered[0]), 1);
    vlSelf->__VicoTriggered[0] = 0;
    VL_UNPACKED_FILL(vlSelf->__VicoTriggered.data(), sizeof(vlSelf->__VicoTriggered[0]), 1);
}
