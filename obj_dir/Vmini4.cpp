// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Model implementation (design independent parts)

#include "Vmini4__pch.h"

//============================================================
// Constructors

Vmini4::Vmini4(VerilatedContext* _vcontextp__, const char* _vcname__)
    : Vmini4{_vcontextp__, _vcname__, true} {}

Vmini4::Vmini4(VerilatedContext* _vcontextp__, const char* _vcname__, bool _vcisRoot__)
    : VerilatedModel{*_vcontextp__}
    , vlSymsp{new Vmini4__Syms(contextp(), this, _vcname__, _vcisRoot__)}
    , m_evalLoop{*this, /*convergeLimit:*/ 10000}
    , rootp{&(vlSymsp->vlInst.TOP)}
{
    // Register model with the context
    contextp()->addModel(this);
}

Vmini4::Vmini4(const char* _vcname__)
    : Vmini4(Verilated::threadContextp(), _vcname__)
{
}

//============================================================
// Destructor

Vmini4::~Vmini4() {
    delete vlSymsp;
}

//============================================================
// Evaluation function

#ifdef VL_DEBUG
void Vmini4___024root___eval_debug_assertions(Vmini4___024root* vlSelf);
#endif  // VL_DEBUG
VL_ATTR_COLD void Vmini4___024root___eval_static(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_initial(Vmini4___024root* vlSelf);
VL_ATTR_COLD bool Vmini4___024root___eval_stl(Vmini4___024root* vlSelf, ::CData/*0:0*/ firstIteration);
void Vmini4___024root___eval_sample(Vmini4___024root* vlSelf);
bool Vmini4___024root___eval_ico(Vmini4___024root* vlSelf, ::CData/*0:0*/ firstIteration);
bool Vmini4___024root___eval_act(Vmini4___024root* vlSelf);
bool Vmini4___024root___eval_inact(Vmini4___024root* vlSelf);
bool Vmini4___024root___eval_nba(Vmini4___024root* vlSelf);
bool Vmini4___024root___eval_obs(Vmini4___024root* vlSelf);
bool Vmini4___024root___eval_react(Vmini4___024root* vlSelf);
void Vmini4___024root___eval_postponed(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_final(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__stl(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__ico(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__act(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__nba(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__obs(Vmini4___024root* vlSelf);
VL_ATTR_COLD void Vmini4___024root___eval_dump_triggers__react(Vmini4___024root* vlSelf);

void Vmini4::eval_step() {
    VL_DEBUG_IF(VL_DBG_MSGF("+++++TOP Evaluate Vmini4::eval_step\n"); );
    m_evalLoop.eval();
}

void Vmini4::evalBegin() {
#ifdef VL_DEBUG
    // Debug assertions
    Vmini4___024root___eval_debug_assertions(&(vlSymsp->vlInst.TOP));
#endif  // VL_DEBUG
    vlSymsp->__Vm_deleter.deleteAll();
}

void Vmini4::evalEnd() {
    // Evaluate cleanup
    Verilated::endOfEval(vlSymsp->__Vm_evalMsgQp);
}

void Vmini4::evalStatic() {
    Vmini4___024root___eval_static(&(vlSymsp->vlInst.TOP));
}

void Vmini4::evalInitial() {
    Vmini4___024root___eval_initial(&(vlSymsp->vlInst.TOP));
}

bool Vmini4::evalStl(bool firstIteration) {
    return Vmini4___024root___eval_stl(&(vlSymsp->vlInst.TOP), firstIteration);
}

void Vmini4::evalSample() {
    Vmini4___024root___eval_sample(&(vlSymsp->vlInst.TOP));
}

bool Vmini4::evalIco(bool firstIteration) {
    return Vmini4___024root___eval_ico(&(vlSymsp->vlInst.TOP), firstIteration);
}

bool Vmini4::evalAct() {
    return Vmini4___024root___eval_act(&(vlSymsp->vlInst.TOP));
}

bool Vmini4::evalInact() {
    return Vmini4___024root___eval_inact(&(vlSymsp->vlInst.TOP));
}

bool Vmini4::evalNba() {
    return Vmini4___024root___eval_nba(&(vlSymsp->vlInst.TOP));
}

bool Vmini4::evalObs() {
    return Vmini4___024root___eval_obs(&(vlSymsp->vlInst.TOP));
}

bool Vmini4::evalReact() {
    return Vmini4___024root___eval_react(&(vlSymsp->vlInst.TOP));
}

void Vmini4::evalPostponed() {
    Vmini4___024root___eval_postponed(&(vlSymsp->vlInst.TOP));
}

void Vmini4::evalFinal() {
    Vmini4___024root___eval_final(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vmini4::dumpTriggersStl() {
    Vmini4___024root___eval_dump_triggers__stl(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vmini4::dumpTriggersIco() {
    Vmini4___024root___eval_dump_triggers__ico(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vmini4::dumpTriggersAct() {
    Vmini4___024root___eval_dump_triggers__act(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vmini4::dumpTriggersNba() {
    Vmini4___024root___eval_dump_triggers__nba(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vmini4::dumpTriggersObs() {
    Vmini4___024root___eval_dump_triggers__obs(&(vlSymsp->vlInst.TOP));
}

VL_ATTR_COLD void Vmini4::dumpTriggersReact() {
    Vmini4___024root___eval_dump_triggers__react(&(vlSymsp->vlInst.TOP));
}

//============================================================
// Events and timing
bool Vmini4::eventsPending() { return false; }

uint64_t Vmini4::nextTimeSlot() {
    VL_FATAL_MT(__FILE__, __LINE__, "", "No delays in the design");
    return 0;
}

//============================================================
// Utilities

const char* Vmini4::name() const {
    return vlSymsp->name();
}

//============================================================
// Invoke final blocks

VL_ATTR_COLD void Vmini4::final() {
    contextp()->executingFinal(true);
    evalFinal();
    contextp()->executingFinal(false);
}

//============================================================
// Implementations of abstract methods from VerilatedModel

const char* Vmini4::hierName() const { return vlSymsp->name(); }
const char* Vmini4::modelName() const { return "Vmini4"; }
unsigned Vmini4::threads() const { return 1; }
void Vmini4::prepareClone() const { contextp()->prepareClone(); }
void Vmini4::atClone() const {
    contextp()->threadPoolpOnClone();
}
