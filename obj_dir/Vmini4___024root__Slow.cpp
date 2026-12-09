// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vmini4.h for the primary calling header

#include "Vmini4__pch.h"

void Vmini4___024root___ctor_var_reset(Vmini4___024root* vlSelf);

void Vmini4___024root__ctor(Vmini4___024root* vlSelf, Vmini4__Syms* symsp, const char* namep) {
    vlSelf->vlSymsp = symsp;
    vlSelf->vlNamep = strdup(namep);
    // Construct members
    // Reset structure values
    Vmini4___024root___ctor_var_reset(vlSelf);
}

Vmini4___024root::Vmini4___024root(Vmini4__Syms* symsp, const char* namep) {
    Vmini4___024root__ctor(this, symsp, namep);
}

void Vmini4___024root__dtor(Vmini4___024root* vlSelf) {
    // Destroy members
    VL_DO_DANGLING(std::free(const_cast<char*>(vlSelf->vlNamep)), vlSelf->vlNamep);
}

Vmini4___024root::~Vmini4___024root() {
    Vmini4___024root__dtor(this);
}
