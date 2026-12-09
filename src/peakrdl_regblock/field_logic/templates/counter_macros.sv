{% macro up_counter(field) -%}
    {%- set signed = field_logic.is_signed_counter(node) %}
    {%- if signed %}
    {%- set storage = field_logic.get_storage_identifier(node) %}
    {%- set cur = "signed_incr_cur" %}
    {%- set cur_expr = field_logic.get_signed("{" + storage + "[" + (node.width-1)|string + "], " + storage + "}") if node.width > 1 else field_logic.get_signed(storage) %}
    {%- set step = field_logic.get_counter_incrvalue(node) %}
    {%- set limit = field_logic.get_counter_incrsaturate_value(node) %}
    {%- set maxpos = field_logic.get_signed_value(2**(node.width - 1) - 1, node.width + 1, node.width) %}
    {%- set lo = ("[" + (node.width-1)|string + ":0]") if node.width > 1 else "" %}
    signed_incr_cur = {{cur_expr}};
    signed_incr_limit = {{limit}};
    if({{field_logic.get_counter_incr_strobe(node)}}) begin // increment
        {%- if field_logic.counter_incrsaturates(node) %}
        signed_incr_result = {{cur}} + {{step}};
        if(signed_incr_result > {{limit}}) begin // up-counter saturated
            next_c = signed_incr_limit{{lo}};
        end else begin
            next_c = signed_incr_result{{lo}};
        end
        {%- else %}
        signed_incr_result = {{cur}} + {{step}};
        {{field_logic.get_field_combo_identifier(node, "overflow")}} = (signed_incr_result > {{maxpos}});
        next_c = signed_incr_result{{lo}};
        {%- endif %}
        load_next_c = '1;
    {%- if not field_logic.counter_incrsaturates(node) %}
    end else begin
        {{field_logic.get_field_combo_identifier(node, "overflow")}} = '0;
    {%- endif %}
    end
    {{field_logic.get_field_combo_identifier(node, "incrthreshold")}} = ({{cur}} >= {{field_logic.get_counter_incrthreshold_value(node)}});
    {%- if field_logic.counter_incrsaturates(node) %}
    {{field_logic.get_field_combo_identifier(node, "incrsaturate")}} = ({{cur}} >= {{limit}});
    {%- endif %}
    {%- else %}
    if({{field_logic.get_counter_incr_strobe(node)}}) begin // increment
        {%- if field_logic.counter_incrsaturates(node) %}
        if((({{node.width+1}})'(next_c) + {{field_logic.get_counter_incrvalue(node)}}) > {{field_logic.get_counter_incrsaturate_value(node)}}) begin // up-counter saturated
            next_c = {{field_logic.get_counter_incrsaturate_value(node)}};
        end else begin
            next_c = next_c + {{field_logic.get_counter_incrvalue(node)}};
        end
        {%- else %}
        {{field_logic.get_field_combo_identifier(node, "overflow")}} = ((({{node.width+1}})'(next_c) + {{field_logic.get_counter_incrvalue(node)}}) > {{get_value(2**node.width - 1, node.width + 1)}});
        next_c = next_c + {{field_logic.get_counter_incrvalue(node)}};
        {%- endif %}
        load_next_c = '1;
    {%- if not field_logic.counter_incrsaturates(node) %}
    end else begin
        {{field_logic.get_field_combo_identifier(node, "overflow")}} = '0;
    {%- endif %}
    end
    {{field_logic.get_field_combo_identifier(node, "incrthreshold")}} = ({{field_logic.get_storage_identifier(node)}} >= {{field_logic.get_counter_incrthreshold_value(node)}});
    {%- if field_logic.counter_incrsaturates(node) %}
    {{field_logic.get_field_combo_identifier(node, "incrsaturate")}} = ({{field_logic.get_storage_identifier(node)}} >= {{field_logic.get_counter_incrsaturate_value(node)}});
    {%- endif %}
    {%- endif %}
{%- endmacro %}


{% macro down_counter(field) -%}
    {%- set signed = field_logic.is_signed_counter(node) %}
    {%- if signed %}
    {%- set storage = field_logic.get_storage_identifier(node) %}
    {%- set cur = "signed_decr_cur" %}
    {%- set cur_expr = field_logic.get_signed("{" + storage + "[" + (node.width-1)|string + "], " + storage + "}") if node.width > 1 else field_logic.get_signed(storage) %}
    {%- set step = field_logic.get_counter_decrvalue(node) %}
    {%- set limit = field_logic.get_counter_decrsaturate_value(node) %}
    {%- set minneg = field_logic.get_signed_value(2**(node.width - 1), node.width + 1, node.width) %}
    {%- set lo = ("[" + (node.width-1)|string + ":0]") if node.width > 1 else "" %}
    signed_decr_cur = {{cur_expr}};
    signed_decr_limit = {{limit}};
    if({{field_logic.get_counter_decr_strobe(node)}}) begin // decrement
        {%- if field_logic.counter_decrsaturates(node) %}
        signed_decr_result = {{cur}} - {{step}};
        if(signed_decr_result < {{limit}}) begin // down-counter saturated
            next_c = signed_decr_limit{{lo}};
        end else begin
            next_c = signed_decr_result{{lo}};
        end
        {%- else %}
        signed_decr_result = {{cur}} - {{step}};
        {{field_logic.get_field_combo_identifier(node, "underflow")}} = (signed_decr_result < {{minneg}});
        next_c = signed_decr_result{{lo}};
        {%- endif %}
        load_next_c = '1;
    {%- if not field_logic.counter_decrsaturates(node) %}
    end else begin
        {{field_logic.get_field_combo_identifier(node, "underflow")}} = '0;
    {%- endif %}
    end
    {{field_logic.get_field_combo_identifier(node, "decrthreshold")}} = ({{cur}} <= {{field_logic.get_counter_decrthreshold_value(node)}});
    {%- if field_logic.counter_decrsaturates(node) %}
    {{field_logic.get_field_combo_identifier(node, "decrsaturate")}} = ({{cur}} <= {{limit}});
    {%- endif %}
    {%- else %}
    if({{field_logic.get_counter_decr_strobe(node)}}) begin // decrement
        {%- if field_logic.counter_decrsaturates(node) %}
        if(({{node.width+1}})'(next_c) < ({{field_logic.get_counter_decrvalue(node)}} + {{field_logic.get_counter_decrsaturate_value(node)}})) begin // down-counter saturated
            next_c = {{field_logic.get_counter_decrsaturate_value(node)}};
        end else begin
            next_c = next_c - {{field_logic.get_counter_decrvalue(node)}};
        end
        {%- else %}
        {{field_logic.get_field_combo_identifier(node, "underflow")}} = (next_c < ({{field_logic.get_counter_decrvalue(node)}}));
        next_c = next_c - {{field_logic.get_counter_decrvalue(node)}};
        {%- endif %}
        load_next_c = '1;
    {%- if not field_logic.counter_decrsaturates(node) %}
    end else begin
        {{field_logic.get_field_combo_identifier(node, "underflow")}} = '0;
    {%- endif %}
    end
    {{field_logic.get_field_combo_identifier(node, "decrthreshold")}} = ({{field_logic.get_storage_identifier(node)}} <= {{field_logic.get_counter_decrthreshold_value(node)}});
    {%- if field_logic.counter_decrsaturates(node) %}
    {{field_logic.get_field_combo_identifier(node, "decrsaturate")}} = ({{field_logic.get_storage_identifier(node)}} <= {{field_logic.get_counter_decrsaturate_value(node)}});
    {%- endif %}
    {%- endif %}
{%- endmacro %}
