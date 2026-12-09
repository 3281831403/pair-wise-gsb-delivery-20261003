from pymtl3 import *


class RegisterFile( Component ):

  def construct( s, Type, nregs=32, rd_ports=1, wr_ports=1,
                const_zero=False ):

    addr_type = mk_bits( max( 1, clog2( nregs ) ) )

    s.raddr = [ InPort( addr_type ) for i in range( rd_ports ) ]
    s.rdata = [ OutPort( Type ) for i in range( rd_ports ) ]

    s.waddr = [ InPort( addr_type ) for i in range( wr_ports ) ]
    s.wdata = [ InPort( Type ) for i in range( wr_ports ) ]
    s.wen   = [ InPort( Bits1 ) for i in range( wr_ports ) ]

    s.regs = [ Wire( Type ) for i in range(nregs) ]

    @update
    def up_rf_read():
      for i in range( rd_ports ):
        s.rdata[i] @= s.regs[ s.raddr[i] ]

    if const_zero:
      @update_ff
      def up_rf_write_constzero():
        for i in range( wr_ports ):
          if s.wen[i] & (s.waddr[i] != 0):
            s.regs[ s.waddr[i] ] <<= s.wdata[i]
    else:
      @update_ff
      def up_rf_write():
        for i in range( wr_ports ):
          if s.wen[i]:
            s.regs[ s.waddr[i] ] <<= s.wdata[i]

class RegisterFileRst( Component ):

  def construct( s, Type, nregs=32, rd_ports=1, wr_ports=1,
                const_zero=False, reset_value=0, gen_width=32 ):

    addr_type = mk_bits( max( 1, clog2( nregs ) ) )
    if isinstance( Type, int ):
      data_type = mk_bits( Type )
    else:
      data_type = Type
    data_width = data_type.nbits
    tag_width = max( gen_width, 32 )
    gen_type = mk_bits( tag_width )
    entry_type = mk_bits( data_width + tag_width )

    s.raddr = [ InPort( addr_type ) for i in range( rd_ports ) ]
    s.rdata = [ OutPort( data_type ) for i in range( rd_ports ) ]

    s.waddr = [ InPort( addr_type ) for i in range( wr_ports ) ]
    s.wdata = [ InPort( data_type ) for i in range( wr_ports ) ]
    s.wen   = [ InPort( Bits1 ) for i in range( wr_ports ) ]

    s.entries = [ Wire( entry_type ) for i in range( nregs ) ]
    s.entry_rd = [ Wire( entry_type ) for i in range( rd_ports ) ]
    s.generation = Wire( gen_type )
    s.next_generation = Wire( gen_type )
    s.write_generation = Wire( gen_type )

    @update
    def up_rf_next_generation():
      if s.generation != 0:
        s.next_generation @= gen_type( s.generation + 1 )
      else:
        s.next_generation @= gen_type( 1 )

    @update
    def up_rf_write_generation():
      if s.reset:
        s.write_generation @= s.next_generation
      else:
        s.write_generation @= s.generation

    @update
    def up_rf_read_entry():
      for i in range( rd_ports ):
        s.entry_rd[i] @= s.entries[ s.raddr[i] ]

    @update
    def up_rf_read():
      for i in range( rd_ports ):
        if s.entry_rd[i][ data_width : data_width + tag_width ] == s.generation:
          s.rdata[i] @= data_type( s.entry_rd[i][ 0 : data_width ] )
        else:
          s.rdata[i] @= reset_value

    @update_ff
    def up_rf_generation():
      if s.reset:
        s.generation <<= s.next_generation

    if const_zero:
      @update_ff
      def up_rf_write_constzero():
        for i in range( wr_ports ):
          if s.wen[i] & (s.waddr[i] != 0):
            s.entries[ s.waddr[i] ] <<= concat(
              s.write_generation, s.wdata[i] )
    else:
      @update_ff
      def up_rf_write():
        for i in range( wr_ports ):
          if s.wen[i]:
            s.entries[ s.waddr[i] ] <<= concat(
              s.write_generation, s.wdata[i] )

