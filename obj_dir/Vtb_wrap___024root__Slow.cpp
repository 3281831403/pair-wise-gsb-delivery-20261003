// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vtb_wrap.h for the primary calling header

#include "Vtb_wrap__pch.h"

void Vtb_wrap___024root___ctor_var_reset(Vtb_wrap___024root* vlSelf);

void Vtb_wrap___024root__ctor(Vtb_wrap___024root* vlSelf, Vtb_wrap__Syms* symsp, const char* namep) {
    vlSelf->vlSymsp = symsp;
    vlSelf->vlNamep = strdup(namep);
    // Construct members
    // Reset structure values
    Vtb_wrap___024root___ctor_var_reset(vlSelf);
}

Vtb_wrap___024root::Vtb_wrap___024root(Vtb_wrap__Syms* symsp, const char* namep) {
    Vtb_wrap___024root__ctor(this, symsp, namep);
}

void Vtb_wrap___024root__dtor(Vtb_wrap___024root* vlSelf) {
    // Destroy members
    VL_DO_DANGLING(std::free(const_cast<char*>(vlSelf->vlNamep)), vlSelf->vlNamep);
}

Vtb_wrap___024root::~Vtb_wrap___024root() {
    Vtb_wrap___024root__dtor(this);
}
