{% if ports %}
// Per-controlled-field write outcome records are exposed as module output ports.
{% else %}
// Per-controlled-field write outcome records are internal observation signals.
logic write_receipt_event;
logic [{{ seq_width - 1 }}:0] write_receipt_seq;
{% for record in records %}
logic {{ record.name }}_valid;
logic [{{ seq_width - 1 }}:0] {{ record.name }}_seq;
logic [{{ record.width - 1 }}:0] {{ record.name }}_select_mask;
logic [{{ record.width - 1 }}:0] {{ record.name }}_grant_mask;
logic [{{ record.width - 1 }}:0] {{ record.name }}_deny_mask;
logic [{{ record.width - 1 }}:0] {{ record.name }}_before_value;
logic [{{ record.width - 1 }}:0] {{ record.name }}_after_value;
logic [{{ record.width - 1 }}:0] {{ record.name }}_changed_mask;
{% endfor %}
{% endif %}

assign write_receipt_event = decoded_req & decoded_req_is_wr;

always_ff {{ get_always_ff_event() }} begin
    if({{ get_resetsignal() }}) begin
        write_receipt_seq <= '0;
        {% for record in records %}
        {{ record.name }}_valid <= 1'b0;
        {{ record.name }}_seq <= '0;
        {{ record.name }}_select_mask <= '0;
        {{ record.name }}_grant_mask <= '0;
        {{ record.name }}_deny_mask <= '0;
        {{ record.name }}_before_value <= '0;
        {{ record.name }}_after_value <= '0;
        {{ record.name }}_changed_mask <= '0;
        {% endfor %}
    end else if(write_receipt_event) begin
        write_receipt_seq <= write_receipt_seq + {{ seq_width }}'d1;
        {% for record in records %}
        if(|({{ record.select_mask }})) begin
            {{ record.name }}_valid <= 1'b1;
            {{ record.name }}_seq <= write_receipt_seq;
            {{ record.name }}_select_mask <= {{ record.select_mask }};
            {{ record.name }}_grant_mask <= {{ record.grant_mask }};
            {{ record.name }}_deny_mask <= {{ record.deny_mask }};
            {{ record.name }}_before_value <= {{ record.before_value }};
            {{ record.name }}_after_value <= {{ record.after_value }};
            {{ record.name }}_changed_mask <= {{ record.changed_mask }};
        end
        {% endfor %}
    end
end
