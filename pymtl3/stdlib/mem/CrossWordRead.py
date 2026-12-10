"""Cross-word assembly for a 16-bit physical word read memory.

A two-byte read at an odd byte address uses the high byte of the first
physical word and the low byte of the next physical word.  The controller
issues one physical read for an aligned request and two tagged physical reads
for a cross-word request.  Upstream completion is reported only after every
required half has returned with a matching transaction tag.

Status 0 is success, 1 is unmapped, and 2 is an explicit downstream reject.
"""

from pymtl3 import (
    Bits1,
    Bits2,
    Component,
    InPort,
    OutPort,
    Wire,
    b1,
    b2,
    clog2,
    concat,
    mk_bits,
    update,
    update_ff,
)


class CrossWordReadStatus:
  OK       = 0
  UNMAPPED = 1
  REJECTED = 2


class CrossWordReadController( Component ):
  def construct(
    s,
    addr_nbits  = 32,
    word_nbits  = 16,
    id_nbits    = 8,
    num_entries = 4,
    epoch_nbits = 4,
  ):
    assert word_nbits == 16
    assert num_entries >= 2
    assert addr_nbits >= 2

    slot_nbits      = max( 1, clog2( num_entries ) )
    word_addr_nbits = addr_nbits - 1
    tag_nbits       = epoch_nbits + slot_nbits + 1

    s.addr_nbits      = addr_nbits
    s.word_nbits      = word_nbits
    s.id_nbits        = id_nbits
    s.num_entries     = num_entries
    s.epoch_nbits     = epoch_nbits
    s.slot_nbits      = slot_nbits
    s.word_addr_nbits = word_addr_nbits
    s.tag_nbits       = tag_nbits

    AddrType   = mk_bits( addr_nbits )
    IdType    = mk_bits( id_nbits )
    WordType  = mk_bits( word_nbits )
    WordAddr  = mk_bits( word_addr_nbits )
    EpochType = mk_bits( epoch_nbits )
    SlotType  = mk_bits( slot_nbits )
    TagType   = mk_bits( tag_nbits )
    StatusType = Bits2

    s.req_addr     = InPort( AddrType )
    s.req_id       = InPort( IdType )
    s.req_valid    = InPort( Bits1 )
    s.req_ready    = OutPort( Bits1 )

    s.resp_id      = OutPort( IdType )
    s.resp_data    = OutPort( WordType )
    s.resp_status  = OutPort( StatusType )
    s.resp_valid   = OutPort( Bits1 )
    s.resp_ready   = InPort( Bits1 )

    s.mem_req_addr   = OutPort( WordAddr )
    s.mem_req_id     = OutPort( TagType )
    s.mem_req_valid  = OutPort( Bits1 )
    s.mem_req_ready  = InPort( Bits1 )

    s.mem_resp_data   = InPort( WordType )
    s.mem_resp_status = InPort( StatusType )
    s.mem_resp_id     = InPort( TagType )
    s.mem_resp_valid  = InPort( Bits1 )
    s.mem_resp_ready  = OutPort( Bits1 )

    s.entry_valid = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.entry_epoch = [ Wire( EpochType ) for _ in range( num_entries ) ]
    s.entry_id    = [ Wire( IdType ) for _ in range( num_entries ) ]
    s.entry_cross = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.entry_base  = [ Wire( WordAddr ) for _ in range( num_entries ) ]

    s.need0   = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.need1   = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.issued0 = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.issued1 = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.got0    = [ Wire( Bits1 ) for _ in range( num_entries ) ]
    s.got1    = [ Wire( Bits1 ) for _ in range( num_entries ) ]

    s.half_data0   = [ Wire( WordType ) for _ in range( num_entries ) ]
    s.half_data1   = [ Wire( WordType ) for _ in range( num_entries ) ]
    s.half_status0 = [ Wire( StatusType ) for _ in range( num_entries ) ]
    s.half_status1 = [ Wire( StatusType ) for _ in range( num_entries ) ]

    s.out_sel = [ Wire( Bits1 ) for _ in range( num_entries ) ]

    @update
    def up_handshakes():
      free_entry = b1( 0 )
      for i in range( num_entries ):
        free_entry = free_entry | ( ~s.entry_valid[i] )
      s.req_ready @= free_entry
      s.mem_resp_ready @= b1( 1 )

    @update
    def up_resp_output():
      s.resp_valid  @= b1( 0 )
      s.resp_id     @= IdType( 0 )
      s.resp_data   @= WordType( 0 )
      s.resp_status @= b2( CrossWordReadStatus.OK )

      for i in range( num_entries ):
        done = (
          s.entry_valid[i]
          & ( s.got0[i] == s.need0[i] )
          & ( s.got1[i] == s.need1[i] )
        )

        lower_done = b1( 0 )
        for j in range( 0, i ):
          lower_done = lower_done | (
            s.entry_valid[j]
            & ( s.got0[j] == s.need0[j] )
            & ( s.got1[j] == s.need1[j] )
          )

        selected = done & ( ~lower_done )
        s.out_sel[i] @= selected

        if selected:
          s.resp_valid @= b1( 1 )
          s.resp_id    @= s.entry_id[i]

          if s.entry_cross[i]:
            if (
              ( s.half_status0[i] == b2( CrossWordReadStatus.OK ) )
              & ( s.half_status1[i] == b2( CrossWordReadStatus.OK ) )
            ):
              s.resp_data @= concat(
                s.half_data1[i][0:8],
                s.half_data0[i][8:16],
              )
            else:
              s.resp_data @= WordType( 0 )

            if s.half_status0[i] == b2( CrossWordReadStatus.OK ):
              s.resp_status @= s.half_status1[i]
            else:
              s.resp_status @= s.half_status0[i]
          else:
            if s.half_status0[i] == b2( CrossWordReadStatus.OK ):
              s.resp_data @= s.half_data0[i]
            else:
              s.resp_data @= WordType( 0 )
            s.resp_status @= s.half_status0[i]

    @update
    def up_mem_request():
      s.mem_req_valid @= b1( 0 )
      s.mem_req_addr  @= WordAddr( 0 )
      s.mem_req_id    @= TagType( 0 )

      scheduler_busy = b1( 0 )
      for i in range( num_entries ):
        first_pending = (
          s.entry_valid[i]
          & s.need0[i]
          & ( ~s.issued0[i] )
        )
        if first_pending & ( ~scheduler_busy ):
          s.mem_req_valid @= b1( 1 )
          s.mem_req_addr  @= s.entry_base[i]
          s.mem_req_id    @= concat(
            s.entry_epoch[i], SlotType( i ), b1( 0 )
          )
        scheduler_busy = scheduler_busy | first_pending

        second_pending = (
          s.entry_valid[i]
          & s.need1[i]
          & s.issued0[i]
          & ( ~s.issued1[i] )
        )
        if second_pending & ( ~scheduler_busy ):
          s.mem_req_valid @= b1( 1 )
          s.mem_req_addr  @= s.entry_base[i] + WordAddr( 1 )
          s.mem_req_id    @= concat(
            s.entry_epoch[i], SlotType( i ), b1( 1 )
          )
        scheduler_busy = scheduler_busy | second_pending

    @update_ff
    def up_sequential():
      if s.reset:
        for i in range( num_entries ):
          s.entry_valid[i]  <<= b1( 0 )
          s.entry_epoch[i]  <<= EpochType( 0 )
          s.entry_id[i]     <<= IdType( 0 )
          s.entry_cross[i] <<= b1( 0 )
          s.entry_base[i]   <<= WordAddr( 0 )
          s.need0[i]        <<= b1( 0 )
          s.need1[i]        <<= b1( 0 )
          s.issued0[i]      <<= b1( 0 )
          s.issued1[i]      <<= b1( 0 )
          s.got0[i]         <<= b1( 0 )
          s.got1[i]         <<= b1( 0 )
          s.half_data0[i]   <<= WordType( 0 )
          s.half_data1[i]   <<= WordType( 0 )
          s.half_status0[i] <<= b2( CrossWordReadStatus.OK )
          s.half_status1[i] <<= b2( CrossWordReadStatus.OK )
      else:
        upstream_accept = s.req_valid & s.req_ready
        if upstream_accept:
          allocation_done = b1( 0 )
          for i in range( num_entries ):
            free_slot = ~s.entry_valid[i]
            if free_slot & ( ~allocation_done ):
              allocation_done = b1( 1 )

              s.entry_valid[i]  <<= b1( 1 )
              s.entry_epoch[i]  <<= s.entry_epoch[i] + EpochType( 1 )
              s.entry_id[i]     <<= s.req_id
              s.entry_cross[i] <<= s.req_addr[0]
              s.entry_base[i]  <<= s.req_addr[1:addr_nbits]

              if s.req_addr[0]:
                s.need0[i] <<= b1( 1 )
                s.need1[i] <<= b1( 1 )
              else:
                s.need0[i] <<= b1( 1 )
                s.need1[i] <<= b1( 0 )

              s.issued0[i]      <<= b1( 0 )
              s.issued1[i]      <<= b1( 0 )
              s.got0[i]         <<= b1( 0 )
              s.got1[i]         <<= b1( 0 )
              s.half_data0[i]   <<= WordType( 0 )
              s.half_data1[i]   <<= WordType( 0 )
              s.half_status0[i] <<= b2( CrossWordReadStatus.OK )
              s.half_status1[i] <<= b2( CrossWordReadStatus.OK )

        downstream_request_accept = s.mem_req_valid & s.mem_req_ready
        if downstream_request_accept:
          response_half = s.mem_req_id[0]
          response_slot = s.mem_req_id[1:1 + slot_nbits]
          for i in range( num_entries ):
            if response_slot == SlotType( i ):
              if response_half == b1( 0 ):
                s.issued0[i] <<= b1( 1 )
              else:
                s.issued1[i] <<= b1( 1 )

        if s.mem_resp_valid:
          response_half = s.mem_resp_id[0]
          response_slot = s.mem_resp_id[1:1 + slot_nbits]
          response_epoch = s.mem_resp_id[1 + slot_nbits:tag_nbits]

          for i in range( num_entries ):
            tag_matches = (
              ( response_slot == SlotType( i ) )
              & ( response_epoch == s.entry_epoch[i] )
              & s.entry_valid[i]
            )

            if (
              tag_matches
              & ( response_half == b1( 0 ) )
              & ( ~s.got0[i] )
            ):
              s.half_data0[i]   <<= s.mem_resp_data
              s.half_status0[i] <<= s.mem_resp_status
              s.got0[i]         <<= b1( 1 )
            elif (
              tag_matches
              & ( response_half == b1( 1 ) )
              & ( ~s.got1[i] )
            ):
              s.half_data1[i]   <<= s.mem_resp_data
              s.half_status1[i] <<= s.mem_resp_status
              s.got1[i]         <<= b1( 1 )

        upstream_response_accept = s.resp_valid & s.resp_ready
        if upstream_response_accept:
          for i in range( num_entries ):
            if s.out_sel[i]:
              s.entry_valid[i] <<= b1( 0 )

  def line_trace( s ):
    upstream = (
      f"UP rq[{int( s.req_valid )}:{int( s.req_ready )}]"
      f" a={int( s.req_addr ) & 0xffff:04x} id={int( s.req_id )} "
      f"rsp[{int( s.resp_valid )}:{int( s.resp_ready )}]"
      f" id={int( s.resp_id )} d={int( s.resp_data ):04x}"
      f" st={int( s.resp_status )}"
    )
    downstream = (
      f"M rq[{int( s.mem_req_valid )}:{int( s.mem_req_ready )}]"
      f" a={int( s.mem_req_addr ):04x} tag={int( s.mem_req_id )}"
      f" rsp[v={int( s.mem_resp_valid )}]"
      f" tag={int( s.mem_resp_id )} d={int( s.mem_resp_data ):04x}"
      f" st={int( s.mem_resp_status )}"
    )
    slots = " ".join(
      f"E{i}:v{int( s.entry_valid[i] )}"
      f"c{int( s.entry_cross[i] )}"
      f"n{int( s.need0[i] )}{int( s.need1[i] )}"
      f"i{int( s.issued0[i] )}{int( s.issued1[i] )}"
      f"g{int( s.got0[i] )}{int( s.got1[i] )}"
      for i in range( s.num_entries )
    )
    return f"{upstream} | {downstream} | {slots}"


SamplingWordReadController = CrossWordReadController
NarrowCrossWordReadAdapter = CrossWordReadController
