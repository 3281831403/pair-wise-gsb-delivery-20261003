{%- if is_subword_group %}
always_ff {{get_always_ff_event(cpuif.reset)}} begin
    if({{get_resetsignal(cpuif.reset)}}) begin
        {{wbuf_prefix}}.pending <= '0;
        {{wbuf_prefix}}.data <= '0;
        {{wbuf_prefix}}.biten <= '0;
        {{wbuf_prefix}}.subwords <= '0;
        {{wbuf_prefix}}.trigger_q <= '0;
        {{wbuf_prefix}}.partial_pending <= '0;
        {{wbuf_prefix}}.partial_data <= '0;
        {{wbuf_prefix}}.partial_biten <= '0;
        {{wbuf_prefix}}.partial_trigger_q <= '0;
    end else begin
        automatic logic [{{n_subwords-1}}:0] subword_wr;
        automatic logic partial_wr;
        subword_wr = '0;
        partial_wr = '0;
        {%- for segment in segments %}
        if({{segment.strobe}} && decoded_req_is_wr) begin
            if({{segment.full_enable}}) begin
                subword_wr[{{loop.index0}}] = 1'b1;
            end else begin
                partial_wr = 1'b1;
            end
        end
        {%- endfor %}

        // Complete-subword writes form a bounded multi-subword group.
        if({{wbuf_prefix}}.trigger_q) begin
            {{wbuf_prefix}}.pending <= '0;
            {{wbuf_prefix}}.data <= '0;
            {{wbuf_prefix}}.biten <= '0;
            {{wbuf_prefix}}.subwords <= '0;
        end
        {%- for segment in segments %}
        if({{segment.strobe}} && decoded_req_is_wr && {{segment.full_enable}}) begin
            {{wbuf_prefix}}.pending <= '1;
            {%- if node.is_msb0_order %}
            if({{wbuf_prefix}}.trigger_q) begin
                {{wbuf_prefix}}.data{{segment.bslice}} <= decoded_wr_data_bswap & decoded_wr_biten_bswap;
                {{wbuf_prefix}}.biten{{segment.bslice}} <= decoded_wr_biten_bswap;
                {{wbuf_prefix}}.subwords <= {{segment.mask}};
            end else begin
                {{wbuf_prefix}}.data{{segment.bslice}} <= ({{wbuf_prefix}}.data{{segment.bslice}} & ~decoded_wr_biten_bswap) | (decoded_wr_data_bswap & decoded_wr_biten_bswap);
                {{wbuf_prefix}}.biten{{segment.bslice}} <= {{wbuf_prefix}}.biten{{segment.bslice}} | decoded_wr_biten_bswap;
                {{wbuf_prefix}}.subwords <= {{wbuf_prefix}}.subwords | {{segment.mask}};
            end
            {%- else %}
            if({{wbuf_prefix}}.trigger_q) begin
                {{wbuf_prefix}}.data{{segment.bslice}} <= decoded_wr_data & decoded_wr_biten;
                {{wbuf_prefix}}.biten{{segment.bslice}} <= decoded_wr_biten;
                {{wbuf_prefix}}.subwords <= {{segment.mask}};
            end else begin
                {{wbuf_prefix}}.data{{segment.bslice}} <= ({{wbuf_prefix}}.data{{segment.bslice}} & ~decoded_wr_biten) | (decoded_wr_data & decoded_wr_biten);
                {{wbuf_prefix}}.biten{{segment.bslice}} <= {{wbuf_prefix}}.biten{{segment.bslice}} | decoded_wr_biten;
                {{wbuf_prefix}}.subwords <= {{wbuf_prefix}}.subwords | {{segment.mask}};
            end
            {%- endif %}
        end
        {%- endfor %}
        if({{wbuf_prefix}}.trigger_q) begin
            {{wbuf_prefix}}.trigger_q <= ((subword_wr & {{required_mask}}) == {{required_mask}});
        end else begin
            {{wbuf_prefix}}.trigger_q <= (|subword_wr) && ((({{wbuf_prefix}}.subwords | subword_wr) & {{required_mask}}) == {{required_mask}});
        end

        // Partial-subword writes are independent, byte-granular commits.
        if({{wbuf_prefix}}.partial_trigger_q) begin
            {{wbuf_prefix}}.partial_pending <= '0;
            {{wbuf_prefix}}.partial_data <= '0;
            {{wbuf_prefix}}.partial_biten <= '0;
        end
        {%- for segment in segments %}
        if({{segment.strobe}} && decoded_req_is_wr && !{{segment.full_enable}}) begin
            {{wbuf_prefix}}.partial_pending <= '1;
            {%- if node.is_msb0_order %}
            if({{wbuf_prefix}}.partial_trigger_q) begin
                {{wbuf_prefix}}.partial_data{{segment.bslice}} <= decoded_wr_data_bswap & decoded_wr_biten_bswap;
                {{wbuf_prefix}}.partial_biten{{segment.bslice}} <= decoded_wr_biten_bswap;
            end else begin
                {{wbuf_prefix}}.partial_data{{segment.bslice}} <= ({{wbuf_prefix}}.partial_data{{segment.bslice}} & ~decoded_wr_biten_bswap) | (decoded_wr_data_bswap & decoded_wr_biten_bswap);
                {{wbuf_prefix}}.partial_biten{{segment.bslice}} <= {{wbuf_prefix}}.partial_biten{{segment.bslice}} | decoded_wr_biten_bswap;
            end
            {%- else %}
            if({{wbuf_prefix}}.partial_trigger_q) begin
                {{wbuf_prefix}}.partial_data{{segment.bslice}} <= decoded_wr_data & decoded_wr_biten;
                {{wbuf_prefix}}.partial_biten{{segment.bslice}} <= decoded_wr_biten;
            end else begin
                {{wbuf_prefix}}.partial_data{{segment.bslice}} <= ({{wbuf_prefix}}.partial_data{{segment.bslice}} & ~decoded_wr_biten) | (decoded_wr_data & decoded_wr_biten);
                {{wbuf_prefix}}.partial_biten{{segment.bslice}} <= {{wbuf_prefix}}.partial_biten{{segment.bslice}} | decoded_wr_biten;
            end
            {%- endif %}
        end
        {%- endfor %}
        {{wbuf_prefix}}.partial_trigger_q <= partial_wr;
    end
end
{%- else %}
always_ff {{get_always_ff_event(cpuif.reset)}} begin
    if({{get_resetsignal(cpuif.reset)}}) begin
        {{wbuf_prefix}}.pending <= '0;
        {{wbuf_prefix}}.data <= '0;
        {{wbuf_prefix}}.biten <= '0;
        {%- if is_own_trigger %}
        {{wbuf_prefix}}.trigger_q <= '0;
        {%- endif %}
    end else begin
        if({{wbuf.get_trigger(node)}}) begin
            {{wbuf_prefix}}.pending <= '0;
            {{wbuf_prefix}}.data <= '0;
            {{wbuf_prefix}}.biten <= '0;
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
        {{wbuf_prefix}}.trigger_q <= {{wbuf.get_raw_trigger(node)}};
        {%- endif %}
    end
end
{%- endif %}
