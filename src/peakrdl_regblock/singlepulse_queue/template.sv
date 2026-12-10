// Command queue for singlepulse field: {{field.get_path()}}
always_comb begin
    {{combo_prefix}}.push = {{write_strobe}} && decoded_req_is_wr && (|({{write_data}} & {{write_biten}}));
    {{combo_prefix}}.pop = ({{prefix}}.count != '0) && ({{ready_input}});
    {{combo_prefix}}.cancel = ({{cancel_input}}) && !{{prefix}}.cancel_q && !{{combo_prefix}}.pop && ({{prefix}}.count != '0);
    {{combo_prefix}}.push_ok = {{combo_prefix}}.push && (({{prefix}}.count != {{depth}}'d{{depth}}) || {{combo_prefix}}.pop || {{combo_prefix}}.cancel);
    {{combo_prefix}}.push_overflow = {{combo_prefix}}.push && !{{combo_prefix}}.push_ok;
    {{combo_prefix}}.count_next = {{prefix}}.count + {{combo_prefix}}.push_ok - {{combo_prefix}}.pop - {{combo_prefix}}.cancel;
end

{%- for name in valid_output_names %}
assign {{output_path}}.{{name}} = ({{prefix}}.count != '0);
{%- endfor %}
{%- for name in status_output_names %}
{%- if name == "accepted" %}
assign {{output_path}}.{{name}} = {{combo_prefix}}.pop;
{%- elif name == "enqueued" %}
assign {{output_path}}.{{name}} = {{combo_prefix}}.push_ok;
{%- elif name == "full" %}
assign {{output_path}}.{{name}} = ({{prefix}}.count == {{depth}}'d{{depth}});
{%- elif name == "pending" %}
assign {{output_path}}.{{name}} = ({{prefix}}.count != '0);
{%- elif name == "data" %}
assign {{output_path}}.{{name}} = ({{prefix}}.count != '0) ? {{prefix}}.data[{{prefix}}.head] : '0;
{%- elif name == "count" %}
assign {{output_path}}.{{name}} = {{prefix}}.count;
{%- endif %}
{%- endfor %}

always_ff {{get_always_ff_event(cpuif.reset)}} begin
    if({{get_resetsignal(cpuif.reset)}}) begin
        {{prefix}}.head <= '0;
        {{prefix}}.tail <= '0;
        {{prefix}}.count <= '0;
        {{prefix}}.cancel_q <= '0;
    end else begin
        {{prefix}}.cancel_q <= {{cancel_input}};
        {{prefix}}.count <= {{combo_prefix}}.count_next;

        if({{combo_prefix}}.pop || {{combo_prefix}}.cancel) begin
            if({{prefix}}.head == {{depth}}'d{{depth - 1}}) begin
                {{prefix}}.head <= '0;
            end else begin
                {{prefix}}.head <= {{prefix}}.head + 1'b1;
            end
        end

        if({{combo_prefix}}.push_ok) begin
            {{prefix}}.data[{{prefix}}.tail] <= {{write_data}} & {{write_biten}};
            if({{prefix}}.tail == {{depth}}'d{{depth - 1}}) begin
                {{prefix}}.tail <= '0;
            end else begin
                {{prefix}}.tail <= {{prefix}}.tail + 1'b1;
            end
        end
    end
end
