// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Model implementation (design independent parts)

#include "Vtb_wrap__pch.h"

//============================================================
// Constructors

Vtb_wrap::Vtb_wrap(VerilatedContext* _vcontextp__, const char* _vcname__)
    : Vtb_wrap{_vcontextp__, _vcname__, true} {}

Vtb_wrap::Vtb_wrap(VerilatedContext* _vcontextp__, const char* _vcname__, bool _vcisRoot__)
    : VerilatedModel{*_vcontextp__}
    , vlSymsp{new Vtb_wrap__Syms(contextp(), this, _vcname__, _vcisRoot__)}
    , m_evalLoop{*this, /*convergeLimit:*/ 10000}
    , clk{vlSymsp->vlInst.TOP.__VprimaryPorts.clk}
    , rst{vlSymsp->vlInst.TOP.__VprimaryPorts.rst}
    , PSEL{vlSymsp->vlInst.TOP.__VprimaryPorts.PSEL}
    , PENABLE{vlSymsp->vlInst.TOP.__VprimaryPorts.PENABLE}
    , PWRITE{vlSymsp->vlInst.TOP.__VprimaryPorts.PWRITE}
    , PADDR{vlSymsp->vlInst.TOP.__VprimaryPorts.PADDR}
    , PWDATA{vlSymsp->vlInst.TOP.__VprimaryPorts.PWDATA}
    , PRDATA{vlSymsp->vlInst.TOP.__VprimaryPorts.PRDATA}
    , PREADY{vlSymsp->vlInst.TOP.__VprimaryPorts.PREADY}
    , PSLVERR{vlSymsp->vlInst.TOP.__VprimaryPorts.PSLVERR}
    , sat_incr{vlSymsp->vlInst.TOP.__VprimaryPorts.sat_incr}
    , sat_decr{vlSymsp->vlInst.TOP.__VprimaryPorts.sat_decr}
    , wrap_incr{vlSymsp->vlInst.TOP.__VprimaryPorts.wrap_incr}
    , wrap_decr{vlSymsp->vlInst.TOP.__VprimaryPorts.wrap_decr}
    , dyn_incr{vlSymsp->vlInst.TOP.__VprimaryPorts.dyn_incr}
    , dyn_decr{vlSymsp->vlInst.TOP.__VprimaryPorts.dyn_decr}
    , dyn_incrvalue{vlSymsp->vlInst.TOP.__VprimaryPorts.dyn_incrvalue}
    , dyn_decrvalue{vlSymsp->vlInst.TOP.__VprimaryPorts.dyn_decrvalue}
    , uns_incr{vlSymsp->vlInst.TOP.__VprimaryPorts.uns_incr}
    , uns_decr{vlSymsp->vlInst.TOP.__VprimaryPorts.uns_decr}
    , sat_value{vlSymsp->vlInst.TOP.__VprimaryPorts.sat_value}
    , sat_incrthreshold{vlSymsp->vlInst.TOP.__VprimaryPorts.sat_incrthreshold}
    , sat_decrthreshold{vlSymsp->vlInst.TOP.__VprimaryPorts.sat_decrthreshold}
    , wrap_value{vlSymsp->vlInst.TOP.__VprimaryPorts.wrap_value}
    , wrap_overflow{vlSymsp->vlInst.TOP.__VprimaryPorts.wrap_overflow}
    , wrap_underflow{vlSymsp->vlInst.TOP.__VprimaryPorts.wrap_underflow}
    , dyn_value{vlSymsp->vlInst.TOP.__VprimaryPorts.dyn_value}
    , uns_value{vlSymsp->vlInst.TOP.__VprimaryPorts.uns_value}
    , __PVT__regblock_pkg{vlSymsp->vlInst.TOP.__PVT__regblock_pkg}
    , rootp{&(vlSymsp->vlInst.TOP)}
{
    // Register model with the context
    contextp()->addModel(this);
}

Vtb_wrap::Vtb_wrap(const char* _vcname__)
    : Vtb_wrap(Verilated::threadContextp(), _vcname__)
{
}

//============================================================
// Destructor

Vtb_wrap::~Vtb_wrap() {
    delete vlSymsp;
}

//============================================================
// Evaluation function

#ifdef VL_DEBUG
void Vtb_wrap___024root___eval_debug_assertions(Vtb_wrap___024root* vlSelf);
#endif  // VL_DEBUG
VL_ATTR_COLD void Vtb_wrap___024root___eval_static(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_initial(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD bool Vtb_wrap___024root___eval_stl(Vtb_wrap___024root* vlSelf, ::CData/*0:0*/ firstIteration);
void Vtb_wrap___024root___eval_sample(Vtb_wrap___024root* vlSelf);
bool Vtb_wrap___024root___eval_ico(Vtb_wrap___024root* vlSelf, ::CData/*0:0*/ firstIteration);
bool Vtb_wrap___024root___eval_act(Vtb_wrap___024root* vlSelf);
bool Vtb_wrap___024root___eval_inact(Vtb_wrap___024root* vlSelf);
bool Vtb_wrap___024root___eval_nba(Vtb_wrap___024root* vlSelf);
bool Vtb_wrap___024root___eval_obs(Vtb_wrap___024root* vlSelf);
bool Vtb_wrap___024root___eval_react(Vtb_wrap___024root* vlSelf);
void Vtb_wrap___024root___eval_postponed(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_final(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__stl(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__ico(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__act(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__nba(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__obs(Vtb_wrap___024root* vlSelf);
VL_ATTR_COLD void Vtb_wrap___024root___eval_dump_triggers__react(Vtb_wrap___024root* vlSelf);

void Vtb_wrap::eval_step() {
    VL_DEBUG_IF(VL_DBG_MSGF("+++++TOP Evaluate Vtb_wrap::eval_step\n"); );
    m_evalLoop.eval();
}

void Vtb_wrap::evalBegin() {
#ifdef VL_DEBUG
    // Debug assertions
    Vtb_wrap___024root___eval_debug_assertions(&(vlSymsp->vlInst.TOP));
#endif  // VL_DEBUG
    vlSymsp->__Vm_deleter.deleteAll();
}

void Vtb_wrap::evalEnd() {
    // Evaluate cleanup
    Verilated::endOfEval(vlSymsp->__Vm_evalMsgQp);
}

void Vtb_wrap::evalStatic() {
    Vtb_wrap___024root___eval_static(&(vlSymsp->vlInst.TOP));
}

void Vtb_wrap::evalInitial() {
    Vtb_wrap___024root___eval_initial(&(vlSymsp->vlInst.TOP));
}

bool Vtb_wrap::evalStl(bool firstIteration) {
    return Vtb_wrap___024root___eval_stl(&(vlSymsp->vlInst.TOP), firstIteration);
}

void Vtb_wrap::evalSample() {
    Vtb_wrap___024root___eval_sample(&(vlSymsp->vlInst.TOP));
}

bool Vtb_wrap::evalIco(bool firstIteration) {
    return Vtb_wrap___024root___eval_ico(&(vlSymsp->vlInst.TOP), firstIteration);
}

bool Vtb_wrap::evalAct() {
    return Vtb_wrap___024root___eval_act(&(vlSymsp->vlInst.TOP));
}

bool Vtb_wrap::evalInact() {
    return Vtb_wrap___024root___eval_inact(&(vlSymsp->vlInst.TOP));
}

bool Vtb_wrap::evalNba() {
    return Vtb_wrap___024root___eval_nba(&(vlSymsp->vlInst.TOP));
}

bool Vtb_wrap::evalObs() {
    return Vtb_wrap___024root___eval_obs(&(vlSymsp->vlInst.TOP));
}

bool Vtb_wrap::evalReact() {
    return Vtb_wrap___024root___eval_react(&(vlSymsp->vlInst.TOP));
}

void Vtb_wrap::evalPostponed() {
    Vtb_wrap___024root___eval_postponed(&(vlSymsp->vlInst.TOP));
}

void Vtb_wrap::evalFinal() {
    Vtb_wrap___024root___eval_final(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vtb_wrap::dumpTriggersStl() {
    Vtb_wrap___024root___eval_dump_triggers__stl(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vtb_wrap::dumpTriggersIco() {
    Vtb_wrap___024root___eval_dump_triggers__ico(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vtb_wrap::dumpTriggersAct() {
    Vtb_wrap___024root___eval_dump_triggers__act(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vtb_wrap::dumpTriggersNba() {
    Vtb_wrap___024root___eval_dump_triggers__nba(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vtb_wrap::dumpTriggersObs() {
    Vtb_wrap___024root___eval_dump_triggers__obs(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vtb_wrap::dumpTriggersReact() {
    Vtb_wrap___024root___eval_dump_triggers__react(&(vlSymsp->vlInst.TOP));
}

//============================================================
// Events and timing
bool Vtb_wrap::eventsPending() { return false; }

uint64_t Vtb_wrap::nextTimeSlot() {
    VL_FATAL_MT(__FILE__, __LINE__, "", "No delays in the design");
    return 0;
}

//============================================================
// Utilities

const char* Vtb_wrap::name() const {
    return vlSymsp->name();
}

//============================================================
// Invoke final blocks

VL_ATTR_COLD void Vtb_wrap::final() {
    contextp()->executingFinal(true);
    evalFinal();
    contextp()->executingFinal(false);
}

//============================================================
// Implementations of abstract methods from VerilatedModel

const char* Vtb_wrap::hierName() const { return vlSymsp->name(); }
const char* Vtb_wrap::modelName() const { return "Vtb_wrap"; }
unsigned Vtb_wrap::threads() const { return 1; }
void Vtb_wrap::prepareClone() const { contextp()->prepareClone(); }
void Vtb_wrap::atClone() const {
    contextp()->threadPoolpOnClone();
}
