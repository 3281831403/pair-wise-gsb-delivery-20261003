// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design internal header
// See Vmini4.h for the primary calling header

#ifndef VERILATED_VMINI4___024ROOT_H_
#define VERILATED_VMINI4___024ROOT_H_  // guard

#include "verilated.h"


class Vmini4__Syms;

class alignas(VL_CACHE_LINE_BYTES) Vmini4___024root final {
  public:

    // TRIVIALLY CONSTRUCTIBLE STATE
    ::VlUnpacked<::QData/*63:0*/, 1> __VstlTriggered;
    ::VlUnpacked<::QData/*63:0*/, 1> __VicoTriggered;

    // INTERNAL VARIABLES
    Vmini4__Syms* vlSymsp;
    const char* vlNamep;

    // CONSTRUCTORS
    Vmini4___024root(Vmini4__Syms* symsp, const char* namep);
    ~Vmini4___024root();
    VL_UNCOPYABLE(Vmini4___024root);
    VL_UNMOVABLE(Vmini4___024root);

    // INTERNAL METHODS
};


#endif  // guard
