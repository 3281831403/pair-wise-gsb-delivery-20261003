// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design implementation internals
// See Vtb_wrap.h for the primary calling header

#include "Vtb_wrap__pch.h"

void Vtb_wrap_regblock_pkg__ctor(Vtb_wrap_regblock_pkg* vlSelf, Vtb_wrap__Syms* symsp, const char* namep) {
    vlSelf->vlSymsp = symsp;
    vlSelf->vlNamep = strdup(namep);
    // Construct members
    // Reset structure values
}

Vtb_wrap_regblock_pkg::Vtb_wrap_regblock_pkg(Vtb_wrap__Syms* symsp, const char* namep) {
    Vtb_wrap_regblock_pkg__ctor(this, symsp, namep);
}

void Vtb_wrap_regblock_pkg__dtor(Vtb_wrap_regblock_pkg* vlSelf) {
    // Destroy members
    VL_DO_DANGLING(std::free(const_cast<char*>(vlSelf->vlNamep)), vlSelf->vlNamep);
}

Vtb_wrap_regblock_pkg::~Vtb_wrap_regblock_pkg() {
    Vtb_wrap_regblock_pkg__dtor(this);
}
