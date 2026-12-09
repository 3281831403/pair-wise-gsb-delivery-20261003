// Verilated -*- C++ -*-
// DESCRIPTION: Verilator output: Design internal header
// See Vtb_wrap.h for the primary calling header

#ifndef VERILATED_VTB_WRAP_REGBLOCK_PKG_H_
#define VERILATED_VTB_WRAP_REGBLOCK_PKG_H_  // guard

#include "verilated.h"
#include "Vtb_wrap_regblock_pkg.h"


class Vtb_wrap__Syms;
struct Vtb_wrap_top___05Fr0___05Fsat___05Fin_t__struct__0 {
    ::CData/*0:0*/ __PVT__incr;
    ::CData/*0:0*/ __PVT__decr;

    bool operator==(const Vtb_wrap_top___05Fr0___05Fsat___05Fin_t__struct__0& rhs) const {
        return __PVT__incr == rhs.__PVT__incr
            && __PVT__decr == rhs.__PVT__decr;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Fsat___05Fin_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Fsat___05Fin_t__struct__0& rhs) const {
        if (__PVT__incr < rhs.__PVT__incr) return true;
        if (rhs.__PVT__incr < __PVT__incr) return false;
        if (__PVT__decr < rhs.__PVT__decr) return true;
        if (rhs.__PVT__decr < __PVT__decr) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Fsat___05Fin_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Fwrap___05Fin_t__struct__0 {
    ::CData/*0:0*/ __PVT__incr;
    ::CData/*0:0*/ __PVT__decr;

    bool operator==(const Vtb_wrap_top___05Fr0___05Fwrap___05Fin_t__struct__0& rhs) const {
        return __PVT__incr == rhs.__PVT__incr
            && __PVT__decr == rhs.__PVT__decr;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Fwrap___05Fin_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Fwrap___05Fin_t__struct__0& rhs) const {
        if (__PVT__incr < rhs.__PVT__incr) return true;
        if (rhs.__PVT__incr < __PVT__incr) return false;
        if (__PVT__decr < rhs.__PVT__decr) return true;
        if (rhs.__PVT__decr < __PVT__decr) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Fwrap___05Fin_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Fdyn___05Fin_t__struct__0 {
    ::CData/*0:0*/ __PVT__incr;
    ::CData/*1:0*/ __PVT__incrvalue;
    ::CData/*0:0*/ __PVT__decr;
    ::CData/*1:0*/ __PVT__decrvalue;

    bool operator==(const Vtb_wrap_top___05Fr0___05Fdyn___05Fin_t__struct__0& rhs) const {
        return __PVT__incr == rhs.__PVT__incr
            && __PVT__incrvalue == rhs.__PVT__incrvalue
            && __PVT__decr == rhs.__PVT__decr
            && __PVT__decrvalue == rhs.__PVT__decrvalue;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Fdyn___05Fin_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Fdyn___05Fin_t__struct__0& rhs) const {
        if (__PVT__incr < rhs.__PVT__incr) return true;
        if (rhs.__PVT__incr < __PVT__incr) return false;
        if (__PVT__incrvalue < rhs.__PVT__incrvalue) return true;
        if (rhs.__PVT__incrvalue < __PVT__incrvalue) return false;
        if (__PVT__decr < rhs.__PVT__decr) return true;
        if (rhs.__PVT__decr < __PVT__decr) return false;
        if (__PVT__decrvalue < rhs.__PVT__decrvalue) return true;
        if (rhs.__PVT__decrvalue < __PVT__decrvalue) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Fdyn___05Fin_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Funs___05Fin_t__struct__0 {
    ::CData/*0:0*/ __PVT__incr;
    ::CData/*0:0*/ __PVT__decr;

    bool operator==(const Vtb_wrap_top___05Fr0___05Funs___05Fin_t__struct__0& rhs) const {
        return __PVT__incr == rhs.__PVT__incr
            && __PVT__decr == rhs.__PVT__decr;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Funs___05Fin_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Funs___05Fin_t__struct__0& rhs) const {
        if (__PVT__incr < rhs.__PVT__incr) return true;
        if (rhs.__PVT__incr < __PVT__incr) return false;
        if (__PVT__decr < rhs.__PVT__decr) return true;
        if (rhs.__PVT__decr < __PVT__decr) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Funs___05Fin_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Fsat___05Fout_t__struct__0 {
    ::CData/*3:0*/ __PVT__value;
    ::CData/*0:0*/ __PVT__incrthreshold;
    ::CData/*0:0*/ __PVT__decrthreshold;

    bool operator==(const Vtb_wrap_top___05Fr0___05Fsat___05Fout_t__struct__0& rhs) const {
        return __PVT__value == rhs.__PVT__value
            && __PVT__incrthreshold == rhs.__PVT__incrthreshold
            && __PVT__decrthreshold == rhs.__PVT__decrthreshold;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Fsat___05Fout_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Fsat___05Fout_t__struct__0& rhs) const {
        if (__PVT__value < rhs.__PVT__value) return true;
        if (rhs.__PVT__value < __PVT__value) return false;
        if (__PVT__incrthreshold < rhs.__PVT__incrthreshold) return true;
        if (rhs.__PVT__incrthreshold < __PVT__incrthreshold) return false;
        if (__PVT__decrthreshold < rhs.__PVT__decrthreshold) return true;
        if (rhs.__PVT__decrthreshold < __PVT__decrthreshold) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Fsat___05Fout_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Fwrap___05Fout_t__struct__0 {
    ::CData/*3:0*/ __PVT__value;
    ::CData/*0:0*/ __PVT__overflow;
    ::CData/*0:0*/ __PVT__underflow;

    bool operator==(const Vtb_wrap_top___05Fr0___05Fwrap___05Fout_t__struct__0& rhs) const {
        return __PVT__value == rhs.__PVT__value
            && __PVT__overflow == rhs.__PVT__overflow
            && __PVT__underflow == rhs.__PVT__underflow;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Fwrap___05Fout_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Fwrap___05Fout_t__struct__0& rhs) const {
        if (__PVT__value < rhs.__PVT__value) return true;
        if (rhs.__PVT__value < __PVT__value) return false;
        if (__PVT__overflow < rhs.__PVT__overflow) return true;
        if (rhs.__PVT__overflow < __PVT__overflow) return false;
        if (__PVT__underflow < rhs.__PVT__underflow) return true;
        if (rhs.__PVT__underflow < __PVT__underflow) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Fwrap___05Fout_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Fdyn___05Fout_t__struct__0 {
    ::CData/*3:0*/ __PVT__value;

    bool operator==(const Vtb_wrap_top___05Fr0___05Fdyn___05Fout_t__struct__0& rhs) const {
        return __PVT__value == rhs.__PVT__value;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Fdyn___05Fout_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Fdyn___05Fout_t__struct__0& rhs) const {
        if (__PVT__value < rhs.__PVT__value) return true;
        if (rhs.__PVT__value < __PVT__value) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Fdyn___05Fout_t__struct__0> : public std::true_type {};
struct Vtb_wrap_top___05Fr0___05Funs___05Fout_t__struct__0 {
    ::CData/*3:0*/ __PVT__value;

    bool operator==(const Vtb_wrap_top___05Fr0___05Funs___05Fout_t__struct__0& rhs) const {
        return __PVT__value == rhs.__PVT__value;
    }
    bool operator!=(const Vtb_wrap_top___05Fr0___05Funs___05Fout_t__struct__0& rhs) const {
        return !(*this == rhs);
    }

    bool operator<(const Vtb_wrap_top___05Fr0___05Funs___05Fout_t__struct__0& rhs) const {
        if (__PVT__value < rhs.__PVT__value) return true;
        if (rhs.__PVT__value < __PVT__value) return false;
        return false;
    }
};
template <>
struct VlIsCustomStruct<Vtb_wrap_top___05Fr0___05Funs___05Fout_t__struct__0> : public std::true_type {};

class alignas(VL_CACHE_LINE_BYTES) Vtb_wrap_regblock_pkg final {
  public:

    // INTERNAL VARIABLES
    Vtb_wrap__Syms* vlSymsp;
    const char* vlNamep;

    // CONSTRUCTORS
    Vtb_wrap_regblock_pkg(Vtb_wrap__Syms* symsp, const char* namep);
    ~Vtb_wrap_regblock_pkg();
    VL_UNCOPYABLE(Vtb_wrap_regblock_pkg);
    VL_UNMOVABLE(Vtb_wrap_regblock_pkg);

    // INTERNAL METHODS
};


#endif  // guard
