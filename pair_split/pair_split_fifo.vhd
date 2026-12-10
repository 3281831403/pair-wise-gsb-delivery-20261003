-- PyXHDL support functions.

library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;

package pyxhdl is
  type uint_array1d is array(natural range <>) of unsigned;
  type uint_array2d is array(natural range <>) of uint_array1d;
  type uint_array3d is array(natural range <>) of uint_array2d;
  type uint_array4d is array(natural range <>) of uint_array3d;

  type sint_array1d is array(natural range <>) of signed;
  type sint_array2d is array(natural range <>) of sint_array1d;
  type sint_array3d is array(natural range <>) of sint_array2d;
  type sint_array4d is array(natural range <>) of sint_array3d;

  type bits_array1d is array(natural range <>) of std_logic_vector;
  type bits_array2d is array(natural range <>) of bits_array1d;
  type bits_array3d is array(natural range <>) of bits_array2d;
  type bits_array4d is array(natural range <>) of bits_array3d;

  type slv_array1d is array(natural range <>) of std_logic;
  type slv_array2d is array(natural range <>) of slv_array1d;
  type slv_array3d is array(natural range <>) of slv_array2d;
  type slv_array4d is array(natural range <>) of slv_array3d;

  type float_array1d is array(natural range <>) of float;
  type float_array2d is array(natural range <>) of float_array1d;
  type float_array3d is array(natural range <>) of float_array2d;
  type float_array4d is array(natural range <>) of float_array3d;

  type bool_array1d is array(natural range <>) of boolean;
  type bool_array2d is array(natural range <>) of bool_array1d;
  type bool_array3d is array(natural range <>) of bool_array2d;
  type bool_array4d is array(natural range <>) of bool_array3d;

  type integer_array1d is array(natural range <>) of integer;
  type integer_array2d is array(natural range <>) of integer_array1d;
  type integer_array3d is array(natural range <>) of integer_array2d;
  type integer_array4d is array(natural range <>) of integer_array3d;

  type real_array1d is array(natural range <>) of real;
  type real_array2d is array(natural range <>) of real_array1d;
  type real_array3d is array(natural range <>) of real_array2d;
  type real_array4d is array(natural range <>) of real_array3d;

  function sint_ifexp(test : in boolean; texp : in signed; fexp : in signed) return signed;
  function uint_ifexp(test : in boolean; texp : in unsigned; fexp : in unsigned) return unsigned;
  function bool_ifexp(test : in boolean; texp : in boolean; fexp : in boolean) return boolean;
  function float_ifexp(test : in boolean; texp : in float; fexp : in float) return float;
  function bits_ifexp(test : in boolean; texp : in std_logic_vector; fexp : in std_logic_vector) return std_logic_vector;
  function bits_ifexp(test : in boolean; texp : in std_logic; fexp : in std_logic) return std_logic;
  function real_ifexp(test : in boolean; texp : in real; fexp : in real) return real;
  function integer_ifexp(test : in boolean; texp : in integer; fexp : in integer) return integer;

  function bits_resize(value : in std_logic; nbits : in natural) return std_logic_vector;
  function bits_resize(value : in std_logic_vector; nbits : in natural) return std_logic_vector;
  function bits_select(value : in std_logic_vector; n : in natural) return std_logic;

  function cvt_unsigned(value : in std_logic; nbits : in natural) return unsigned;
  function cvt_signed(value : in std_logic; nbits : in natural) return signed;

  function cvt_unsigned(value : in std_logic_vector; nbits : in natural) return unsigned;
  function cvt_signed(value : in std_logic_vector; nbits : in natural) return signed;

  function cvt_bits(value : in unsigned) return std_logic_vector;

  function bit_shl(value : in unsigned; nbits : in natural) return unsigned;
  function bit_shr(value : in unsigned; nbits : in natural) return unsigned;

  function bit_shl(value : in std_logic_vector; nbits : in natural) return std_logic_vector;
  function bit_shr(value : in std_logic_vector; nbits : in natural) return std_logic_vector;

  function float_equal(value : in float; ref_value : in real; eps: in real) return boolean;
  function float_equal(value : in real; ref_value : in real; eps: in real) return boolean;
end package;

package body pyxhdl is
  function sint_ifexp(test : in boolean; texp : in signed; fexp : in signed) return signed is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function uint_ifexp(test : in boolean; texp : in unsigned; fexp : in unsigned) return unsigned is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function bool_ifexp(test : in boolean; texp : in boolean; fexp : in boolean) return boolean is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function float_ifexp(test : in boolean; texp : in float; fexp : in float) return float is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function bits_ifexp(test : in boolean; texp : in std_logic_vector; fexp : in std_logic_vector) return std_logic_vector is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function bits_ifexp(test : in boolean; texp : in std_logic; fexp : in std_logic) return std_logic is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function real_ifexp(test : in boolean; texp : in real; fexp : in real) return real is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function integer_ifexp(test : in boolean; texp : in integer; fexp : in integer) return integer is
  begin
    if test then
      return texp;
    else
      return fexp;
    end if;
  end function;

  function bits_resize(value : in std_logic; nbits : in natural) return std_logic_vector is
    variable res : std_logic_vector(nbits - 1 downto 0) := (others => '0');
  begin
    res(0) := value;
    return res;
  end function;

  function bits_resize(value : in std_logic_vector; nbits : in natural) return std_logic_vector is
    variable res : std_logic_vector(nbits - 1 downto 0) := (others => '0');
  begin
    if nbits >= value'length then
      res(value'length - 1 downto 0) := value;
    else
      res := value(nbits - 1 downto 0);
    end if;
    return res;
  end function;

  function bits_select(value : in std_logic_vector; n : in natural) return std_logic is
  begin
    return value(n);
  end function;

  function cvt_unsigned(value : in std_logic; nbits : in natural) return unsigned is
  begin
    return unsigned(bits_resize(value, nbits));
  end function;

  function cvt_signed(value : in std_logic; nbits : in natural) return signed is
  begin
    return signed(bits_resize(value, nbits));
  end function;

  function cvt_unsigned(value : in std_logic_vector; nbits : in natural) return unsigned is
  begin
    return unsigned(bits_resize(value, nbits));
  end function;

  function cvt_signed(value : in std_logic_vector; nbits : in natural) return signed is
  begin
    return signed(bits_resize(value, nbits));
  end function;

  function cvt_bits(value : in unsigned) return std_logic_vector is
  begin
    -- This API exists because std_logic_vector(value)(0) is illegal, while
    -- cvt_bits(value)(0) is. Go figure.
    return std_logic_vector(value);
  end function;

  function bit_shl(value : in unsigned; nbits : in natural) return unsigned is
  begin
    return shift_left(value, nbits);
  end function;

  function bit_shr(value : in unsigned; nbits : in natural) return unsigned is
  begin
    return shift_right(value, nbits);
  end function;

  function bit_shl(value : in std_logic_vector; nbits : in natural) return std_logic_vector is
  begin
    return std_logic_vector(shift_left(unsigned(value), nbits));
  end function;

  function bit_shr(value : in std_logic_vector; nbits : in natural) return std_logic_vector is
  begin
    return std_logic_vector(shift_right(unsigned(value), nbits));
  end function;

  function float_equal(value : in float; ref_value : in real; eps: in real) return boolean is
    variable xvalue : real := to_real(value);
    variable toll : real := realmax(abs(xvalue), abs(ref_value)) * eps;
  begin
    return abs(xvalue - ref_value) <= toll;
  end function;

  function float_equal(value : in real; ref_value : in real; eps: in real) return boolean is
    variable toll : real := realmax(abs(value), abs(ref_value)) * eps;
  begin
    return abs(value - ref_value) <= toll;
  end function;
end package body;


library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;
use std.textio.all;

library work;
use work.all;

-- Entity "PairSplitTest" is "PairSplitTest" with:
-- 	args={}
-- 	kwargs={clock_frequency=1.000e+08, width=8, depth=8, num_pairs=16}
entity PairSplitTest is
end entity;
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;
use std.textio.all;

library work;
use work.all;

-- Entity "Clock" is "Clock" with:
-- 	args={'CLK': 'bits(1)'}
-- 	kwargs={}
entity Clock is
  port (
    CLK : out std_logic
  );
end entity;
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;
use std.textio.all;

library work;
use work.all;

-- Entity "PairSplitFifo" is "PairSplitFifo" with:
-- 	args={'IFC': 'InterfaceView(addr_size:3, depth:8, width:8, CLK:bits(1), RST_N:bits(1), FLUSH:bits(1), WUP:bits(1), WDATA:bits(16), LUP:bits(1), RUP:bits(1), LDOUT:bits(8), RDOUT:bits(8), LVALID:bits(1), RVALID:bits(1), WFULL:bits(1), WSPACE:uint(4), TRUNC:bits(1))'}
-- 	kwargs={}
entity PairSplitFifo is
  port (
    IFC_CLK : in std_logic;
    IFC_RST_N : in std_logic;
    IFC_FLUSH : in std_logic;
    IFC_WUP : in std_logic;
    IFC_WDATA : in std_logic_vector(15 downto 0);
    IFC_LUP : in std_logic;
    IFC_RUP : in std_logic;
    IFC_LDOUT : out std_logic_vector(7 downto 0);
    IFC_RDOUT : out std_logic_vector(7 downto 0);
    IFC_LVALID : out std_logic;
    IFC_RVALID : out std_logic;
    IFC_WFULL : out std_logic;
    IFC_WSPACE : out unsigned(3 downto 0);
    IFC_TRUNC : out std_logic
  );
end entity;
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;
use std.textio.all;

library work;
use work.all;

-- Entity "PairSplitTest" is "PairSplitTest" with:
-- 	args={}
-- 	kwargs={clock_frequency=1.000e+08, width=8, depth=8, num_pairs=16}
architecture behavior of PairSplitTest is
  signal CLK : std_logic;
  signal RST_N : std_logic;
  signal PairSplit_FLUSH : std_logic;
  signal PairSplit_WUP : std_logic;
  signal PairSplit_LUP : std_logic;
  signal PairSplit_RUP : std_logic;
  signal PairSplit_WDATA : std_logic_vector(15 downto 0);
  signal PairSplit_LDOUT : std_logic_vector(7 downto 0);
  signal PairSplit_RDOUT : std_logic_vector(7 downto 0);
  signal PairSplit_LVALID : std_logic;
  signal PairSplit_RVALID : std_logic;
  signal PairSplit_WFULL : std_logic;
  signal PairSplit_WSPACE : unsigned(3 downto 0);
  signal PairSplit_TRUNC : std_logic;
begin
  Clock_1 : entity Clock
  port map (
    CLK => CLK
  );
  PairSplitFifo_1 : entity PairSplitFifo
  port map (
    IFC_CLK => CLK,
    IFC_RST_N => RST_N,
    IFC_FLUSH => PairSplit_FLUSH,
    IFC_WUP => PairSplit_WUP,
    IFC_WDATA => PairSplit_WDATA,
    IFC_LUP => PairSplit_LUP,
    IFC_RUP => PairSplit_RUP,
    IFC_LDOUT => PairSplit_LDOUT,
    IFC_RDOUT => PairSplit_RDOUT,
    IFC_LVALID => PairSplit_LVALID,
    IFC_RVALID => PairSplit_RVALID,
    IFC_WFULL => PairSplit_WFULL,
    IFC_WSPACE => PairSplit_WSPACE,
    IFC_TRUNC => PairSplit_TRUNC
  );
  test_run : process
  begin
    RST_N <= '0';
    PairSplit_FLUSH <= '0';
    PairSplit_WUP <= '0';
    PairSplit_LUP <= '0';
    PairSplit_RUP <= '0';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(0, 16));
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    RST_N <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(33025, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(33282, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(33539, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(33796, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(34053, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(34310, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(34567, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(34824, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(35081, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(35338, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(35595, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(35852, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(36109, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(36366, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(36623, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(36880, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '0';
    PairSplit_LUP <= '0';
    if PairSplit_LVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(129, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000001)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(130, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000010)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(131, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000011)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(132, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000100)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(133, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000101)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(134, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000110)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(135, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10000111)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(136, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001000)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(137, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001001)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(138, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001010)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(139, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001011)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(140, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001100)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(141, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001101)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(142, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001110)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(143, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10001111)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(144, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 10010000)" & LF);
    end if;
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_RUP <= '0';
    if PairSplit_LVALID /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 0)" & LF);
    end if;
    if PairSplit_RVALID /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 0)" & LF);
    end if;
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(16657, 16));
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(16914, 16));
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(17171, 16));
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(17428, 16));
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(17, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010001)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(65, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000001)" & LF);
    end if;
    if PairSplit_LVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(17, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010001)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(65, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000001)" & LF);
    end if;
    if PairSplit_LVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(17, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010001)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(65, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000001)" & LF);
    end if;
    if PairSplit_LVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_RVALID /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 1)" & LF);
    end if;
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(17, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010001)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(65, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000001)" & LF);
    end if;
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(18, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010010)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(66, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000010)" & LF);
    end if;
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(19, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010011)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(67, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000011)" & LF);
    end if;
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_LDOUT /= pyxhdl.cvt_bits(to_unsigned(20, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LDOUT = " & to_string(PairSplit_LDOUT) & " (should be 00010100)" & LF);
    end if;
    if PairSplit_RDOUT /= pyxhdl.cvt_bits(to_unsigned(68, 8)) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RDOUT = " & to_string(PairSplit_RDOUT) & " (should be 01000100)" & LF);
    end if;
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_LUP <= '0';
    PairSplit_RUP <= '0';
    if PairSplit_LVALID /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 0)" & LF);
    end if;
    if PairSplit_RVALID /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 0)" & LF);
    end if;
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(1797, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(2311, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(2825, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(3339, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(3853, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(4367, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(4881, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(5395, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(5909, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(6423, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(6937, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(7451, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(7965, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(8479, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(8993, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(9507, 16));
    PairSplit_LUP <= '1';
    PairSplit_RUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '0';
    PairSplit_LUP <= '0';
    PairSplit_RUP <= '0';
    if PairSplit_WFULL /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_WFULL = " & to_string(PairSplit_WFULL) & " (should be 0)" & LF);
    end if;
    PairSplit_WUP <= '1';
    PairSplit_WDATA <= pyxhdl.cvt_bits(to_unsigned(42330, 16));
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_WUP <= '0';
    PairSplit_LUP <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_LUP <= '0';
    PairSplit_FLUSH <= '1';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    PairSplit_FLUSH <= '0';
    wait until rising_edge(CLK);
    wait until falling_edge(CLK);
    if PairSplit_TRUNC /= '1' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_TRUNC = " & to_string(PairSplit_TRUNC) & " (should be 1)" & LF);
    end if;
    if PairSplit_LVALID /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_LVALID = " & to_string(PairSplit_LVALID) & " (should be 0)" & LF);
    end if;
    if PairSplit_RVALID /= '0' then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_RVALID = " & to_string(PairSplit_RVALID) & " (should be 0)" & LF);
    end if;
    if PairSplit_WSPACE /= to_unsigned(8, 4) then
      write(output, "ERR: " & to_string(now, 1 ns) & " Output mismatch: PairSplit_WSPACE = " & to_hstring(PairSplit_WSPACE) & " (should be 8)" & LF);
    end if;
    std.env.finish;
    wait;
  end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;
use std.textio.all;

library work;
use work.all;

-- Entity "Clock" is "Clock" with:
-- 	args={'CLK': 'bits(1)'}
-- 	kwargs={}
architecture behavior of Clock is
begin
  run : process
  begin
    CLK <= '0';
    wait for 5 ns;
    CLK <= '1';
    wait for 5 ns;
  end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use ieee.float_pkg.all;
use std.textio.all;

library work;
use work.all;

-- Entity "PairSplitFifo" is "PairSplitFifo" with:
-- 	args={'IFC': 'InterfaceView(addr_size:3, depth:8, width:8, CLK:bits(1), RST_N:bits(1), FLUSH:bits(1), WUP:bits(1), WDATA:bits(16), LUP:bits(1), RUP:bits(1), LDOUT:bits(8), RDOUT:bits(8), LVALID:bits(1), RVALID:bits(1), WFULL:bits(1), WSPACE:uint(4), TRUNC:bits(1))'}
-- 	kwargs={}
architecture behavior of PairSplitFifo is
  signal mem : pyxhdl.bits_array1d(0 to 7)(15 downto 0);
  signal wcnt : unsigned(3 downto 0);
  signal lcnt : unsigned(3 downto 0);
  signal rcnt : unsigned(3 downto 0);
  signal lpop : std_logic;
  signal rpop : std_logic;
  signal push : std_logic;
  signal l_lag : unsigned(3 downto 0);
  signal r_lag : unsigned(3 downto 0);
  signal max_lag : unsigned(3 downto 0);
begin
  lpop <= IFC_LUP and IFC_LVALID;
  rpop <= IFC_RUP and IFC_RVALID;
  l_lag <= wcnt - lcnt;
  r_lag <= wcnt - rcnt;
  max_lag <= pyxhdl.uint_ifexp(l_lag >= r_lag, l_lag, r_lag);
  IFC_WSPACE <= 8 - max_lag;
  IFC_WFULL <= pyxhdl.cvt_bits(to_unsigned(pyxhdl.integer_ifexp(max_lag = to_unsigned(8, 4), 1, 0), 1))(0);
  push <= IFC_WUP and (not IFC_WFULL);
  IFC_LVALID <= pyxhdl.cvt_bits(to_unsigned(pyxhdl.integer_ifexp(lcnt /= wcnt, 1, 0), 1))(0);
  IFC_RVALID <= pyxhdl.cvt_bits(to_unsigned(pyxhdl.integer_ifexp(rcnt /= wcnt, 1, 0), 1))(0);
  IFC_LDOUT <= mem(to_integer(lcnt(2 downto 0)))(7 downto 0);
  IFC_RDOUT <= mem(to_integer(rcnt(2 downto 0)))(15 downto 8);
  write : process (IFC_CLK)
  begin
    if rising_edge(IFC_CLK) then
      if push = '1' then
        mem(to_integer(wcnt(2 downto 0))) <= IFC_WDATA;
      end if;
    end if;
  end process;
  seq : process (IFC_CLK)
  begin
    if rising_edge(IFC_CLK) then
      if IFC_RST_N /= '1' then
        wcnt <= to_unsigned(0, 4);
        lcnt <= to_unsigned(0, 4);
        rcnt <= to_unsigned(0, 4);
        IFC_TRUNC <= '0';
      elsif IFC_FLUSH = '1' then
        IFC_TRUNC <= pyxhdl.cvt_bits(to_unsigned(pyxhdl.integer_ifexp(lcnt /= rcnt, 1, 0), 1))(0);
        wcnt <= to_unsigned(0, 4);
        lcnt <= to_unsigned(0, 4);
        rcnt <= to_unsigned(0, 4);
      else
        IFC_TRUNC <= '0';
        if push = '1' then
          wcnt <= wcnt + 1;
        end if;
        if lpop = '1' then
          lcnt <= lcnt + 1;
        end if;
        if rpop = '1' then
          rcnt <= rcnt + 1;
        end if;
      end if;
    end if;
  end process;
end architecture;
