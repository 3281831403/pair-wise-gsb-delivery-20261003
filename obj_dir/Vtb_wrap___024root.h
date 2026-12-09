// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design internal header
// See Vtb_wrap.h for the primary calling header

#ifndef VERILATED_VTB_WRAP___024ROOT_H_
#define VERILATED_VTB_WRAP___024ROOT_H_  // guard

#include "verilated.h"
class Vtb_wrap_regblock_pkg;


class Vtb_wrap__Syms;

class alignas(VL_CACHE_LINE_BYTES) Vtb_wrap___024root final {
  public:
    // CELLS
    Vtb_wrap_regblock_pkg* __PVT__regblock_pkg;

    // TOP LEVEL PORTS
    union {
        struct {
            VL_IN8(clk,0,0);
            VL_IN8(rst,0,0);
            VL_IN8(PSEL,0,0);
            VL_IN8(PENABLE,0,0);
            VL_IN8(PWRITE,0,0);
            VL_IN(PADDR,31,0);
            VL_IN(PWDATA,31,0);
            VL_OUT(PRDATA,31,0);
            VL_OUT8(PREADY,0,0);
            VL_OUT8(PSLVERR,0,0);
            VL_IN8(sat_incr,0,0);
            VL_IN8(sat_decr,0,0);
            VL_IN8(wrap_incr,0,0);
            VL_IN8(wrap_decr,0,0);
            VL_IN8(dyn_incr,0,0);
            VL_IN8(dyn_decr,0,0);
            VL_IN8(dyn_incrvalue,1,0);
            VL_IN8(dyn_decrvalue,1,0);
            VL_IN8(uns_incr,0,0);
            VL_IN8(uns_decr,0,0);
            VL_OUT8(sat_value,3,0);
            VL_OUT8(sat_incrthreshold,0,0);
            VL_OUT8(sat_decrthreshold,0,0);
            VL_OUT8(wrap_value,3,0);
            VL_OUT8(wrap_overflow,0,0);
            VL_OUT8(wrap_underflow,0,0);
            VL_OUT8(dyn_value,3,0);
            VL_OUT8(uns_value,3,0);
        } __VprimaryPorts;
    };

    // TRIVIALLY CONSTRUCTIBLE STATE
    ::CData/*0:0*/ tb_wrap__DOT__dut__DOT__cpuif_req;
    ::CData/*0:0*/ tb_wrap__DOT__dut__DOT__cpuif_req_is_wr;
    ::CData/*2:0*/ tb_wrap__DOT__dut__DOT__cpuif_addr;
    ::CData/*0:0*/ tb_wrap__DOT__dut__DOT__cpuif_wr_ack;
    ::CData/*0:0*/ tb_wrap__DOT__dut__DOT__is_active;
    ::CData/*3:0*/ tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__uns__DOT____PVT__value;
    ::CData/*3:0*/ tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__dyn__DOT____PVT__value;
    ::CData/*3:0*/ tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__wrap__DOT____PVT__value;
    ::CData/*3:0*/ tb_wrap__DOT__dut__DOT__field_storage__DOT____PVT__r0__DOT____PVT__sat__DOT____PVT__value;
    ::CData/*0:0*/ tb_wrap__DOT__dut__DOT__readback_done;
    ::CData/*0:0*/ __Vdfg_Regularize_312;
    ::CData/*4:0*/ __Vdfg_Regularize_313;
    ::CData/*3:0*/ __Vdfg_Regularize_314;
    ::CData/*3:0*/ __Vdfg_Regularize_315;
    ::CData/*4:0*/ __Vdfg_Regularize_318;
    ::CData/*4:0*/ __Vdfg_Regularize_321;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__clk__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__rst__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__PSEL__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__PENABLE__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__PWRITE__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__sat_incr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__sat_decr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__wrap_incr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__wrap_decr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__dyn_incr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__dyn_decr__0;
    ::CData/*1:0*/ __Vtrigprevexpr___TOP__dyn_incrvalue__0;
    ::CData/*1:0*/ __Vtrigprevexpr___TOP__dyn_decrvalue__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__uns_incr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__uns_decr__0;
    ::CData/*0:0*/ __Vtrigprevexpr___TOP__clk__1;
    ::IData/*31:0*/ tb_wrap__DOT__dut__DOT__cpuif_wr_data;
    ::IData/*31:0*/ __Vtrigprevexpr___TOP__PADDR__0;
    ::IData/*31:0*/ __Vtrigprevexpr___TOP__PWDATA__0;
    ::VlUnpacked<::QData/*63:0*/, 1> __VstlTriggered;
    ::VlUnpacked<::QData/*63:0*/, 2> __VicoTriggered;
    ::VlUnpacked<::QData/*63:0*/, 1> __VactTriggered;
    ::VlUnpacked<::QData/*63:0*/, 1> __VnbaTriggered;

    // INTERNAL VARIABLES
    Vtb_wrap__Syms* vlSymsp;
    const char* vlNamep;

    // CONSTRUCTORS
    Vtb_wrap___024root(Vtb_wrap__Syms* symsp, const char* namep);
    ~Vtb_wrap___024root();
    VL_UNCOPYABLE(Vtb_wrap___024root);
    VL_UNMOVABLE(Vtb_wrap___024root);

    // INTERNAL METHODS
};


#endif  // guard
