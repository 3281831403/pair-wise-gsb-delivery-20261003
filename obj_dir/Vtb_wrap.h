// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Primary model header
//
// This header should be included by all source files instantiating the design.
// The class here is then constructed to instantiate the design.
// See the Verilator manual for examples.

#ifndef VERILATED_VTB_WRAP_H_
#define VERILATED_VTB_WRAP_H_  // guard

#include "verilated.h"

class Vtb_wrap__Syms;
class Vtb_wrap___024root;
class Vtb_wrap_regblock_pkg;


// This class is the main interface to the Verilated model
class alignas(VL_CACHE_LINE_BYTES) Vtb_wrap VL_NOT_FINAL : public VerilatedModel {
    friend class Vtb_wrap__Syms;
  private:
    // Symbol table holding complete model state (owned by this class)
    Vtb_wrap__Syms* const vlSymsp;
    // Evaluation loop
    VerilatedEvalLoop m_evalLoop;

  public:

    // CONSTEXPR CAPABILITIES
    // Verilated with --trace?
    static constexpr bool traceCapable = false;

    // PORTS
    // The application code writes and reads these signals to
    // propagate new values into/out from the Verilated model.
    VL_IN8(&clk,0,0);
    VL_IN8(&rst,0,0);
    VL_IN8(&PSEL,0,0);
    VL_IN8(&PENABLE,0,0);
    VL_IN8(&PWRITE,0,0);
    VL_IN(&PADDR,31,0);
    VL_IN(&PWDATA,31,0);
    VL_OUT(&PRDATA,31,0);
    VL_OUT8(&PREADY,0,0);
    VL_OUT8(&PSLVERR,0,0);
    VL_IN8(&sat_incr,0,0);
    VL_IN8(&sat_decr,0,0);
    VL_IN8(&wrap_incr,0,0);
    VL_IN8(&wrap_decr,0,0);
    VL_IN8(&dyn_incr,0,0);
    VL_IN8(&dyn_decr,0,0);
    VL_IN8(&dyn_incrvalue,1,0);
    VL_IN8(&dyn_decrvalue,1,0);
    VL_IN8(&uns_incr,0,0);
    VL_IN8(&uns_decr,0,0);
    VL_OUT8(&sat_value,3,0);
    VL_OUT8(&sat_incrthreshold,0,0);
    VL_OUT8(&sat_decrthreshold,0,0);
    VL_OUT8(&wrap_value,3,0);
    VL_OUT8(&wrap_overflow,0,0);
    VL_OUT8(&wrap_underflow,0,0);
    VL_OUT8(&dyn_value,3,0);
    VL_OUT8(&uns_value,3,0);

    // CELLS
    // Public to allow access to /* verilator public */ items.
    // Otherwise the application code can consider these internals.
    Vtb_wrap_regblock_pkg* const __PVT__regblock_pkg;

    // Root instance pointer to allow access to model internals,
    // including inlined /* verilator public_flat_* */ items.
    Vtb_wrap___024root* const rootp;

    // CONSTRUCTORS
    /// Construct the model; called by application code
    /// If contextp is null, then the model will use the default global context
    /// If name is "", then makes a wrapper with a
    /// single model invisible with respect to DPI scope names.
    explicit Vtb_wrap(VerilatedContext* contextp, const char* name = "TOP");
    explicit Vtb_wrap(const char* name = "TOP");
    /// Destroy the model; called (often implicitly) by application code
    virtual ~Vtb_wrap();
  private:
    VL_UNCOPYABLE(Vtb_wrap);  ///< Copying not allowed

  protected:
    Vtb_wrap(VerilatedContext* contextp, const char* name, bool isRoot);

  public:
    // API METHODS
    /// Evaluate the model.  Application must call when inputs change.
    void eval() { eval_step(); }
    /// Evaluate when calling multiple units/models per time step.
    void eval_step();
    /// Evaluate at end of a timestep for tracing, when using eval_step().
    /// Application must call after all eval() and before time changes.
    void eval_end_step() {}
    /// Simulation complete, run final blocks.  Application must call on completion.
    void final();
    /// Are there scheduled events to handle?
    bool eventsPending();
    /// Returns time at next time slot. Aborts if !eventsPending()
    uint64_t nextTimeSlot();
    /// Trace signals in the model; called by application code
    void trace(VerilatedTraceBaseC* tfp, int levels, int options = 0) { contextp()->trace(tfp, levels, options); }
    /// Retrieve name of this model instance (as passed to constructor).
    const char* name() const;

    // Abstract methods from VerilatedModel
    const char* hierName() const override final;
    const char* modelName() const override final;
    unsigned threads() const override final;
    /// Prepare for cloning the model at the process level (e.g. fork in Linux)
    /// Release necessary resources. Called before cloning.
    void prepareClone() const;
    /// Re-init after cloning the model at the process level (e.g. fork in Linux)
    /// Re-allocate necessary resources. Called after cloning.
    void atClone() const;
  private:

    // Internal functions - the model's evaluation entry points
    void evalBegin() override final;
    void evalEnd() override final;
    void evalStatic() override final;
    void evalInitial() override final;
    bool evalStl(bool firstIteration) override final;
    void evalSample() override final;
    bool evalIco(bool firstIteration) override final;
    bool evalAct() override final;
    bool evalInact() override final;
    bool evalNba() override final;
    bool evalObs() override final;
    bool evalReact() override final;
    void evalPostponed() override final;
    void evalFinal() override final;
    void dumpTriggersStl() override final;
    void dumpTriggersIco() override final;
    void dumpTriggersAct() override final;
    void dumpTriggersNba() override final;
    void dumpTriggersObs() override final;
    void dumpTriggersReact() override final;
};

#endif  // guard
