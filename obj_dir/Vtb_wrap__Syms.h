// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Symbol table internal header
//
// Internal details; most calling programs do not need this header,
// unless using verilator public meta comments.

#ifndef VERILATED_VTB_WRAP__SYMS_H_
#define VERILATED_VTB_WRAP__SYMS_H_  // guard

#include "verilated.h"

// INCLUDE MODEL CLASS

#include "Vtb_wrap.h"

// INCLUDE MODULE CLASSES
#include "Vtb_wrap___024root.h"
#include "Vtb_wrap_regblock_pkg.h"

// SYMS CLASS (contains all model state)
class alignas(VL_CACHE_LINE_BYTES) Vtb_wrap__Syms final : public VerilatedSyms {
  public:
    // INTERNAL STATE
    Vtb_wrap* const __Vm_modelp;
    const bool __Vm_isRoot;
    std::string __Vm_topNames[2];
    VlDeleter __Vm_deleter;
    bool& __Vm_didInit;

    // MODULE INSTANCE STATE
    union {
        struct {
            Vtb_wrap___024root             TOP;
        } vlInst;
    };

    // CONSTRUCTORS
    Vtb_wrap__Syms(VerilatedContext* contextp, Vtb_wrap* modelp, const char* namep, bool isRoot);
    ~Vtb_wrap__Syms();

    // METHODS
    const char* name() const { return vlInst.TOP.vlNamep; }
};

#endif  // guard
