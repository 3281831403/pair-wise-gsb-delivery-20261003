from gateforge.concepts import Interface
from gateforge.core import Reg, Wire
from gateforge.dsl import _else, _elseif, _if, always, cond, const, namespace, reg, wire


class Shifter:

    class _Interface(Interface["_Interface"]):
        clk: Wire
        setSig: Wire
        dir: Wire
        input: Wire
        output: Reg

    iface: _Interface


    def __init__(self, size: int = 32):
        self.size = size
        with namespace("Shifter"):
            self.iface = Shifter._Interface.Create(
                clk=wire("CLK").input,
                setSig=wire("SET").input,
                dir=wire("DIR").input,
                input=wire(size, "IN").input,
                output=reg(size, "OUT").output)


    def __call__(self):

        with always(self.iface.clk.negedge):
            with _if(self.iface.setSig):
                self.iface.output <<= self.iface.input
            with _elseif(self.iface.dir):
                self.iface.output <<= self.iface.output[self.size - 2:0] % self.iface.output[self.size - 1]
            with _else():
                self.iface.output <<= self.iface.output[0] % self.iface.output[self.size - 1:1]


def ShifterModule(size: int = 32):

    shifter = Shifter(size)

    shifter.iface.external.Assign(
        clk=wire("CLK").input.port,
        setSig=wire("SET").input.port,
        dir=wire("DIR").input.port,
        input=wire(shifter.size, "IN").input.port,
        output=reg(shifter.size, "OUT").output.port)

    shifter()


def _sampling_bit_width(value: int) -> int:
    return max(1, int(value).bit_length())


def _sampling_or_chain(items):
    result = items[0]
    for item in items[1:]:
        result = result | item
    return result


def _sampling_priority_lowest(conditions, width: int):
    result = const(len(conditions) - 1, width)
    for index in range(len(conditions) - 1, -1, -1):
        result = cond(conditions[index], const(index, width), result)
    return result


def _sampling_extend(value, width: int):
    if width <= 1:
        return value
    return const(0, width - 1) % value


def SamplingModule(data_width: int = 8,
                  capacity: int = 4,
                  latency: int = 1,
                  tag_width: int = 4,
                  channel_width: int = 2,
                  tick_width: int = 32):
    if data_width < 1:
        raise ValueError("data_width must be positive")
    if capacity < 1:
        raise ValueError("capacity must be positive")
    if latency < 1:
        raise ValueError("latency must be positive")
    if tag_width < 1 or channel_width < 1 or tick_width < 1:
        raise ValueError("widths must be positive")

    capacity = int(capacity)
    index_width = _sampling_bit_width(capacity - 1)
    count_width = _sampling_bit_width(capacity)
    timer_width = _sampling_bit_width(latency)
    source_width = 2

    clk = wire("clk").input.port
    rst = wire("rst").input.port
    enable = wire("enable").input.port
    control = wire("control", 4).input.port
    close_valid = wire("close_valid").input.port
    close_channel = wire("close_channel", channel_width).input.port

    input_valid = wire("input_valid").input.port
    input_empty = wire("input_empty").input.port
    input_data = wire("input_data", data_width).input.port
    input_tag = wire("input_tag", tag_width).input.port
    input_channel = wire("input_channel", channel_width).input.port

    state_valid = wire("state_valid").input.port
    state_data = wire("state_data", data_width).input.port
    state_tag = wire("state_tag", tag_width).input.port
    state_channel = wire("state_channel", channel_width).input.port

    sample_data = reg("sample_data", data_width).output.port
    sample_valid = reg("sample_valid").output.port
    last_source = reg("last_source", source_width).output.port
    last_accept_source = reg("last_accept_source", source_width).output.port
    last_tag = reg("last_tag", tag_width).output.port
    last_channel = reg("last_channel", channel_width).output.port
    last_accept_tick = reg("last_accept_tick", tick_width).output.port
    last_complete_tick = reg("last_complete_tick", tick_width).output.port

    input_accept_tick = reg("input_accept_tick", tick_width).output.port
    state_accept_tick = reg("state_accept_tick", tick_width).output.port
    input_complete_tick = reg("input_complete_tick", tick_width).output.port
    state_complete_tick = reg("state_complete_tick", tick_width).output.port
    input_last_data = reg("input_last_data", data_width).output.port
    state_last_data = reg("state_last_data", data_width).output.port
    input_last_tag = reg("input_last_tag", tag_width).output.port
    state_last_tag = reg("state_last_tag", tag_width).output.port

    input_accepted = reg("input_accepted").output.port
    state_accepted = reg("state_accepted").output.port
    input_completed = reg("input_completed").output.port
    state_completed = reg("state_completed").output.port
    value_updated = reg("value_updated").output.port
    input_denied = reg("input_denied").output.port
    state_denied = reg("state_denied").output.port
    empty_opportunity = reg("empty_opportunity").output.port
    channel_closed = reg("channel_closed").output.port

    occupancy = wire("occupancy", count_width).output.port
    slot_status = wire("slot_status", capacity).output.port
    ready_status = wire("ready_status", capacity).output.port
    full = wire("full").output.port
    not_full = wire("not_full").output.port
    empty = wire("empty").output.port
    busy = wire("busy").output.port
    input_ready = wire("input_ready").output.port
    state_ready = wire("state_ready").output.port
    capacity_limit = wire("capacity_limit", count_width).output.port

    cycle_count = reg("cycle_count", tick_width).output.port
    accepted_count = reg("accepted_count", tick_width).output.port
    completed_count = reg("completed_count", tick_width).output.port
    rejected_count = reg("rejected_count", tick_width).output.port
    empty_count = reg("empty_count", tick_width).output.port
    closed_count = reg("closed_count", tick_width).output.port

    control_observed = wire("control_observed", 4)
    control_observed <<= control

    slot_valid = reg("slot_valid").array(capacity)
    slot_ready = reg("slot_ready").array(capacity)
    slot_source = reg("slot_source", source_width).array(capacity)
    slot_data = reg("slot_data", data_width).array(capacity)
    slot_tag = reg("slot_tag", tag_width).array(capacity)
    slot_channel = reg("slot_channel", channel_width).array(capacity)
    slot_remaining = reg("slot_remaining", timer_width).array(capacity)

    input_request = wire("input_request")
    input_request <<= input_valid & (input_empty == 0)

    empty_now = wire("empty_now")
    empty_now <<= input_valid & input_empty

    cancel_terms = [
        close_valid & slot_valid[index] &
        (slot_channel[index] == close_channel)
        for index in range(capacity)
    ]
    close_match_now = wire("close_match_now")
    close_match_now <<= _sampling_or_chain(cancel_terms)

    ready_terms = []
    finish_terms = []
    candidate_terms = []
    for index in range(capacity):
        canceled = cancel_terms[index]
        ready = slot_ready[index] & ~canceled
        finishing = (
            slot_valid[index] & ~slot_ready[index] &
            (slot_remaining[index] == const(1, timer_width)) & ~canceled)
        ready_terms.append(ready)
        finish_terms.append(finishing)
        candidate_terms.append(ready | finishing)

    publish_index = wire("publish_index", index_width)
    publish_index <<= _sampling_priority_lowest(candidate_terms, index_width)

    publish_selected_terms = []
    input_publish_terms = []
    state_publish_terms = []
    for index in range(capacity):
        selected = candidate_terms[index] & (
            publish_index == const(index, index_width))
        publish_selected_terms.append(selected)
        input_publish_terms.append(
            selected & (slot_source[index] == const(1, source_width)))
        state_publish_terms.append(
            selected & (slot_source[index] == const(2, source_width)))

    publish_now = wire("publish_now")
    publish_now <<= _sampling_or_chain(publish_selected_terms)
    input_completed_now = wire("input_completed_now")
    input_completed_now <<= _sampling_or_chain(input_publish_terms)
    state_completed_now = wire("state_completed_now")
    state_completed_now <<= _sampling_or_chain(state_publish_terms)

    completion_count = const(0, tick_width)
    completion_count = completion_count + _sampling_extend(publish_now, tick_width)

    occupancy_expression = const(0, count_width)
    for index in range(capacity):
        occupancy_expression = occupancy_expression + _sampling_extend(
            slot_valid[index], count_width)
    occupancy <<= occupancy_expression

    capacity_const = const(capacity, count_width)
    full <<= occupancy == capacity_const
    not_full <<= occupancy < capacity_const
    empty <<= occupancy == const(0, count_width)
    busy <<= occupancy != const(0, count_width)
    capacity_limit <<= capacity_const
    input_ready <<= enable & (occupancy < capacity_const)
    state_ready <<= enable & (occupancy < capacity_const)

    slot_status_expression = slot_valid[capacity - 1]
    for index in range(capacity - 2, -1, -1):
        slot_status_expression = slot_status_expression % slot_valid[index]
    slot_status <<= slot_status_expression

    ready_status_expression = slot_ready[capacity - 1]
    for index in range(capacity - 2, -1, -1):
        ready_status_expression = ready_status_expression % slot_ready[index]
    ready_status <<= ready_status_expression

    capacity_available = occupancy < capacity_const
    one_free_slot = occupancy == const(capacity - 1, count_width)

    input_admit = wire("input_admit")
    input_admit <<= enable & input_request & capacity_available

    state_admit = wire("state_admit")
    state_admit <<= (
        enable & state_valid & capacity_available &
        ~(input_admit & one_free_slot))

    input_deny = wire("input_deny")
    input_deny <<= input_request & ~input_admit
    state_deny = wire("state_deny")
    state_deny <<= state_valid & ~state_admit

    first_free = wire("first_free", index_width)
    first_free <<= _sampling_priority_lowest(
        [slot_valid[index] == 0 for index in range(capacity)],
        index_width)

    second_free_terms = []
    for index in range(capacity):
        second_free_terms.append(
            (slot_valid[index] == 0) &
            (first_free != const(index, index_width)))
    second_free = wire("second_free", index_width)
    second_free <<= _sampling_priority_lowest(
        second_free_terms, index_width)

    state_alloc_index = wire("state_alloc_index", index_width)
    state_alloc_index <<= input_admit.cond(second_free, first_free)

    accepted_increment = (
        _sampling_extend(input_admit, tick_width) +
        _sampling_extend(state_admit, tick_width))
    rejected_increment = (
        _sampling_extend(input_deny, tick_width) +
        _sampling_extend(state_deny, tick_width))
    empty_increment = _sampling_extend(empty_now, tick_width)
    closed_increment = _sampling_extend(close_match_now, tick_width)

    with always(clk.posedge):
        with _if(rst):
            cycle_count <<= 0
            accepted_count <<= 0
            completed_count <<= 0
            rejected_count <<= 0
            empty_count <<= 0
            closed_count <<= 0

            sample_data <<= 0
            sample_valid <<= 0
            last_source <<= 0
            last_accept_source <<= 0
            last_tag <<= 0
            last_channel <<= 0
            last_accept_tick <<= 0
            last_complete_tick <<= 0
            input_accept_tick <<= 0
            state_accept_tick <<= 0
            input_complete_tick <<= 0
            state_complete_tick <<= 0
            input_last_data <<= 0
            state_last_data <<= 0
            input_last_tag <<= 0
            state_last_tag <<= 0

            input_accepted <<= 0
            state_accepted <<= 0
            input_completed <<= 0
            state_completed <<= 0
            value_updated <<= 0
            input_denied <<= 0
            state_denied <<= 0
            empty_opportunity <<= 0
            channel_closed <<= 0

            for index in range(capacity):
                slot_valid[index] <<= 0
                slot_ready[index] <<= 0
                slot_source[index] <<= 0
                slot_data[index] <<= 0
                slot_tag[index] <<= 0
                slot_channel[index] <<= 0
                slot_remaining[index] <<= 0

        with _else():
            cycle_count <<= cycle_count + 1

            input_accepted <<= input_admit
            state_accepted <<= state_admit
            input_completed <<= input_completed_now
            state_completed <<= state_completed_now
            value_updated <<= publish_now
            input_denied <<= input_deny
            state_denied <<= state_deny
            empty_opportunity <<= empty_now
            channel_closed <<= close_match_now

            accepted_count <<= accepted_count + accepted_increment
            completed_count <<= completed_count + completion_count
            rejected_count <<= rejected_count + rejected_increment
            empty_count <<= empty_count + empty_increment
            closed_count <<= closed_count + closed_increment

            with _if(close_match_now):
                for index in range(capacity):
                    with _if(cancel_terms[index]):
                        slot_valid[index] <<= 0
                        slot_ready[index] <<= 0

            for index in range(capacity):
                with _if(publish_selected_terms[index]):
                    sample_data <<= slot_data[index]
                    sample_valid <<= 1
                    last_source <<= slot_source[index]
                    last_tag <<= slot_tag[index]
                    last_channel <<= slot_channel[index]
                    last_complete_tick <<= cycle_count + 1
                    with _if(slot_source[index] == const(1, source_width)):
                        input_complete_tick <<= cycle_count + 1
                        input_last_data <<= slot_data[index]
                        input_last_tag <<= slot_tag[index]
                    with _else():
                        with _if(slot_source[index] == const(2, source_width)):
                            state_complete_tick <<= cycle_count + 1
                            state_last_data <<= slot_data[index]
                            state_last_tag <<= slot_tag[index]
                    slot_valid[index] <<= 0
                    slot_ready[index] <<= 0

                with _if(finish_terms[index] &
                         ~publish_selected_terms[index]):
                    slot_ready[index] <<= 1
                    slot_remaining[index] <<= 0

            for index in range(capacity):
                with _if(slot_valid[index] & ~slot_ready[index] &
                         ~cancel_terms[index] &
                         (slot_remaining[index] != const(1, timer_width))):
                    slot_remaining[index] <<= slot_remaining[index] - 1

            with _if(input_admit):
                input_accept_tick <<= cycle_count + 1
                last_accept_tick <<= cycle_count + 1
                last_accept_source <<= const(1, source_width)
                slot_valid[first_free] <<= 1
                slot_ready[first_free] <<= 0
                slot_source[first_free] <<= const(1, source_width)
                slot_data[first_free] <<= input_data
                slot_tag[first_free] <<= input_tag
                slot_channel[first_free] <<= input_channel
                slot_remaining[first_free] <<= const(latency, timer_width)

            with _if(state_admit):
                state_accept_tick <<= cycle_count + 1
                last_accept_tick <<= cycle_count + 1
                last_accept_source <<= const(2, source_width)
                slot_valid[state_alloc_index] <<= 1
                slot_ready[state_alloc_index] <<= 0
                slot_source[state_alloc_index] <<= const(2, source_width)
                slot_data[state_alloc_index] <<= state_data
                slot_tag[state_alloc_index] <<= state_tag
                slot_channel[state_alloc_index] <<= state_channel
                slot_remaining[state_alloc_index] <<= const(latency, timer_width)


def SampleModule(data_width: int = 8,
                 capacity: int = 4,
                 latency: int = 1,
                 tag_width: int = 4,
                 channel_width: int = 2,
                 tick_width: int = 32):
    return SamplingModule(
        data_width=data_width,
        capacity=capacity,
        latency=latency,
        tag_width=tag_width,
        channel_width=channel_width,
        tick_width=tick_width)


SamplerModule = SamplingModule
DualSourceSampleModule = SamplingModule


if __name__=="__main__":
    ShifterModule()
