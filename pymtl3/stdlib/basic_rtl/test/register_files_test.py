"""
=============================================================================
register_files_test.py
=============================================================================
Unit tests for the warm-reset register file.
"""
from pymtl3 import *
from pymtl3.stdlib.test_utils import TestVectorSimulator

from ..register_files import RegisterFileRst


class WarmRegisterFile2( Component ):

  def construct( s, nregs=32, const_zero=True ):

    addr_type = mk_bits( max( 1, clog2( nregs ) ) )

    s.raddr0 = InPort( addr_type )
    s.raddr1 = InPort( addr_type )
    s.waddr0 = InPort( addr_type )
    s.waddr1 = InPort( addr_type )
    s.wdata0 = InPort( Bits8 )
    s.wdata1 = InPort( Bits8 )
    s.wen0   = InPort( Bits1 )
    s.wen1   = InPort( Bits1 )
    s.rdata0 = OutPort( Bits8 )
    s.rdata1 = OutPort( Bits8 )

    s.rf = RegisterFileRst( Bits8, nregs, rd_ports=2, wr_ports=2,
                            const_zero=const_zero )

    connect( s.rf.raddr[0], s.raddr0 )
    connect( s.rf.raddr[1], s.raddr1 )
    connect( s.rf.waddr[0], s.waddr0 )
    connect( s.rf.waddr[1], s.waddr1 )
    connect( s.rf.wdata[0], s.wdata0 )
    connect( s.rf.wdata[1], s.wdata1 )
    connect( s.rf.wen[0], s.wen0 )
    connect( s.rf.wen[1], s.wen1 )
    connect( s.rf.rdata[0], s.rdata0 )
    connect( s.rf.rdata[1], s.rdata1 )


def run_test( model, test_vectors, cmdline_opts ):

  def tv_in( model, tv ):
    model.raddr0 @= tv[1]
    model.raddr1 @= tv[2]
    model.waddr0 @= tv[3]
    model.waddr1 @= tv[4]
    model.wdata0 @= tv[5]
    model.wdata1 @= tv[6]
    model.wen0   @= tv[7]
    model.wen1   @= tv[8]
    model.reset  @= tv[0]

  def tv_out( model, tv ):
    assert model.rdata0 == tv[9]
    assert model.rdata1 == tv[10]

  sim = TestVectorSimulator( model, test_vectors, tv_in, tv_out )
  sim.run_test( cmdline_opts )


def test_warm_reset( cmdline_opts, no_translation ):

  test_vectors = [
    # reset  ra0 ra1  wa0 wa1  wd0  wd1   en0 en1  rd0 rd1
    [ 0,     7,  9,   0,  0,   0,   0,    0,  0,   0,  0   ],
    [ 0,     7,  9,   7,  9,   0xA3,0xEF, 1,  1,   0,  0   ],
    [ 0,     7,  9,   0,  0,   0,   0,    0,  0,   0xA3,0xEF],
    [ 1,     7,  9,   5,  0,   0x11,0,    1,  0,   0xA3,0xEF],
    [ 0,     5,  7,   0,  0,   0,   0,    0,  0,   0x11,0  ],
    [ 0,     7,  0,   7,  7,   0x22,0x33, 1,  1,   0,  0   ],
    [ 0,     7,  9,   0,  0,   0,   0,    0,  0,   0x33,0  ],
    [ 0,     0,  9,   0,  9,   0x55,0x66, 1,  1,   0,  0   ],
    [ 0,     0,  9,   0,  0,   0,   0,    0,  0,   0,  0x66],
    [ 1,     7,  9,   0,  0,   0,   0,    0,  0,   0x33,0x66],
    [ 1,     7,  9,   0,  0,   0,   0,    0,  0,   0,  0   ],
    [ 1,     7,  9,   0,  0,   0,   0,    0,  0,   0,  0   ],
    [ 0,     7,  9,   0,  0,   0,   0,    0,  0,   0,  0   ],
    [ 0,     9,  0,   9,  0,   0x44,0,    1,  0,   0,  0   ],
    [ 0,     9,  7,   0,  0,   0,   0,    0,  0,   0x44,0  ],
  ]

  run_test( WarmRegisterFile2( 32 ), test_vectors, cmdline_opts )
  run_test( WarmRegisterFile2( 512 ), test_vectors, cmdline_opts )


def test_zero_address( cmdline_opts, no_translation ):

  test_vectors = [
    # reset  ra0 ra1  wa0 wa1  wd0  wd1   en0 en1  rd0 rd1
    [ 0,     0,  3,   0,  3,   0x55,0xAA, 1,  1,   0,  0   ],
    [ 0,     0,  3,   0,  0,   0,   0,    0,  0,   0,  0xAA],
    [ 0,     0,  3,   0,  3,   0x77,0xBB, 1,  1,   0,  0xAA],
    [ 0,     0,  3,   0,  0,   0,   0,    0,  0,   0,  0xBB],
  ]

  run_test( WarmRegisterFile2( 32, const_zero=True ), test_vectors, cmdline_opts )

  test_vectors = [
    # reset  ra0 ra1  wa0 wa1  wd0  wd1   en0 en1  rd0 rd1
    [ 0,     0,  3,   0,  3,   0x55,0xAA, 1,  1,   0,  0   ],
    [ 0,     0,  3,   0,  0,   0,   0,    0,  0,   0x55,0xAA],
    [ 0,     0,  3,   0,  3,   0x77,0xBB, 1,  1,   0x55,0xAA],
    [ 0,     0,  3,   0,  0,   0,   0,    0,  0,   0x77,0xBB],
  ]

  run_test( WarmRegisterFile2( 32, const_zero=False ), test_vectors, cmdline_opts )
