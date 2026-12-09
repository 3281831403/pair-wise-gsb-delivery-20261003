// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Symbol table internal header
//
// Internal details; most calling programs do not need this header,
// unless using verilator public meta comments.

#ifndef VERILATED_VMINI4__SYMS_H_
#define VERILATED_VMINI4__SYMS_H_  // guard

#include "verilated.h"

// INCLUDE MODEL CLASS

#include "Vmini4.h"

// INCLUDE MODULE CLASSES
#include "Vmini4___024root.h"

// SYMS CLASS (contains all model state)
class alignas(VL_CACHE_LINE_BYTES) Vmini4__Syms final : public VerilatedSyms {
  public:
    // INTERNAL STATE
    Vmini4* const __Vm_modelp;
    const bool __Vm_isRoot;
    std::string __Vm_topNames[2];
    VlDeleter __Vm_deleter;
    bool& __Vm_didInit;

    // MODULE INSTANCE STATE
    union {
        struct {
            Vmini4___024root               TOP;
        } vlInst;
    };

    // CONSTRUCTORS
    Vmini4__Syms(VerilatedContext* contextp, Vmini4* modelp, const char* namep, bool isRoot);
    ~Vmini4__Syms();

    // METHODS
    const char* name() const { return vlInst.TOP.vlNamep; }
};

#endif  // guard
