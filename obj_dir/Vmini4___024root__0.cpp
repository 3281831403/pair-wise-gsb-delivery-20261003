// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vmini4.h for the primary calling header

#include "Vmini4__pch.h"

void Vmini4___024root___eval_sample(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_sample\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

#ifdef VL_DEBUG
VL_ATTR_COLD void Vmini4___024root___dump_triggers__ico(const ::VlUnpacked<::QData/*63:0*/, 1> &triggers, const ::std::string &tag);
#endif  // VL_DEBUG

bool Vmini4___024root___eval_ico(Vmini4___024root* vlSelf, ::CData/*0:0*/ firstIteration) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_ico\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    vlSelfRef.__VicoTriggered[0U] = ((0xfffffffffffffffeULL 
                                      & vlSelfRef.__VicoTriggered[0U]) 
                                     | (::IData)((::IData)(firstIteration)));
#ifdef VL_DEBUG
    if (VL_UNLIKELY(vlSymsp->_vm_contextp__->debug())) {
        Vmini4___024root___dump_triggers__ico(vlSelfRef.__VicoTriggered, "ico"s);
    }
#endif
    return (0U);
}

bool Vmini4___024root___eval_act(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_act\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

bool Vmini4___024root___eval_inact(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_inact\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

bool Vmini4___024root___eval_nba(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_nba\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

bool Vmini4___024root___eval_obs(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_obs\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

bool Vmini4___024root___eval_react(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_react\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
    // Body
    return (0U);
}

void Vmini4___024root___eval_postponed(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_postponed\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}

bool Vmini4___024root___trigger_anySet__ico(const ::VlUnpacked<::QData/*63:0*/, 1> &in) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___trigger_anySet__ico\n"); );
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

#ifdef VL_DEBUG
void Vmini4___024root___eval_debug_assertions(Vmini4___024root* vlSelf) {
    VL_DEBUG_IF(VL_DBG_MSGF("+    Vmini4___024root___eval_debug_assertions\n"); );
    Vmini4__Syms* const __restrict vlSymsp VL_ATTR_UNUSED = vlSelf->vlSymsp;
    auto& vlSelfRef = std::ref(*vlSelf).get();
}
#endif  // VL_DEBUG
