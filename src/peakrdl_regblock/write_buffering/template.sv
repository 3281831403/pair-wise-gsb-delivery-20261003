always_ff {{get_always_ff_event(cpuif.reset)}} begin
    if({{get_resetsignal(cpuif.reset)}}) begin
        {{wbuf_prefix}}.pending <= '0;
        {{wbuf_prefix}}.data <= '0;
        {{wbuf_prefix}}.biten <= '0;
        {%- if is_own_trigger %}
        {{wbuf_prefix}}.trigger_q <= '0;
        {%- if coverage_group %}
        {{wbuf_prefix}}.group_segments <= '0;
        {%- endif %}
        {%- endif %}
    end else begin
        {%- if coverage_group %}
        automatic logic [{{n_segments-1}}:0] wbuf_write_mask;
        automatic logic [{{n_segments-1}}:0] wbuf_group_base;
        automatic logic [{{n_segments-1}}:0] wbuf_next_segments;
        automatic logic wbuf_write_full;
        automatic logic wbuf_standalone_partial;
        {%- endif %}

        if({{wbuf.get_trigger(node)}}) begin
            {{wbuf_prefix}}.pending <= '0;
            {{wbuf_prefix}}.data <= '0;
            {{wbuf_prefix}}.biten <= '0;
            {%- if coverage_group %}
            {{wbuf_prefix}}.group_segments <= '0;
            {%- endif %}
        end
        {%- for segment in segments %}
        if({{segment.strobe}} && decoded_req_is_wr) begin
            {{wbuf_prefix}}.pending <= '1;
            {%- if node.is_msb0_order %}
            {{wbuf_prefix}}.data{{segment.bslice}} <= ({{wbuf_prefix}}.data{{segment.bslice}} & ~decoded_wr_biten_bswap) | (decoded_wr_data_bswap & decoded_wr_biten_bswap);
            {{wbuf_prefix}}.biten{{segment.bslice}} <= {{wbuf_prefix}}.biten{{segment.bslice}} | decoded_wr_biten_bswap;
            {%- else %}
            {{wbuf_prefix}}.data{{segment.bslice}} <= ({{wbuf_prefix}}.data{{segment.bslice}} & ~decoded_wr_biten) | (decoded_wr_data & decoded_wr_biten);
            {{wbuf_prefix}}.biten{{segment.bslice}} <= {{wbuf_prefix}}.biten{{segment.bslice}} | decoded_wr_biten;
            {%- endif %}
        end
        {%- endfor %}
        {%- if is_own_trigger %}
        {%- if coverage_group %}
        wbuf_write_mask = '0;
        wbuf_write_full = 1'b0;
        {%- for segment in segments %}
        if({{segment.strobe}} && decoded_req_is_wr) begin
            wbuf_write_mask[{{segment.index}}] = 1'b1;
            wbuf_write_full = &({{segment.biten}});
        end
        {%- endfor %}
        wbuf_group_base = {{wbuf_prefix}}.trigger_q ? '0 : {{wbuf_prefix}}.group_segments;
        wbuf_next_segments = wbuf_group_base | wbuf_write_mask;
        {{wbuf_prefix}}.group_segments <= wbuf_next_segments;

        wbuf_standalone_partial =
            (wbuf_write_mask == {{n_segments}}'d{{highest_segment_mask}}) &&
            !wbuf_write_full &&
            (wbuf_group_base == '0);
        {{wbuf_prefix}}.trigger_q <= ((&wbuf_next_segments) || wbuf_standalone_partial) ? 1'b1 : 1'b0;
        {%- else %}
        {{wbuf_prefix}}.trigger_q <= {{wbuf.get_raw_trigger(node)}};
        {%- endif %}
        {%- endif %}
    end
end
