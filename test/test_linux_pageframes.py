import struct

from volatility3.framework import contexts
from volatility3.framework.layers import intel, physical
from volatility3.plugins.linux import proc

PRESENT = 0x7
VA = 0x1000


def build_process_layers():
    """Build independent process page maps over one physical memory image."""
    memory = bytearray(0x1A000)

    def put(table, index, value):
        struct.pack_into("<Q", memory, table + 8 * index, value)

    def connect(pml4, pdpt, pd, pt, data):
        put(pml4, 0, pdpt | PRESENT)
        put(pdpt, 0, pd | PRESENT)
        put(pd, 0, pt | PRESENT)
        put(pt, 1, data | PRESENT)

    connect(0x1000, 0x2000, 0x3000, 0x4000, 0x5000)
    connect(0x6000, 0x7000, 0x8000, 0x9000, 0xA000)

    connect(0xB000, 0xC000, 0xD000, 0xE000, 0x5000)
    put(0xE000, 0, 0x5000 | PRESENT)
    put(0xE000, 1, 0)

    put(0xF000, 0, 0x1A000 | PRESENT)

    connect(0x10000, 0x11000, 0x12000, 0x13000, 0x5000)

    context = contexts.Context()
    context.add_layer(
        physical.BufferDataLayer(
            context, "test.memory", "memory_layer", bytes(memory)
        )
    )

    layers = {}
    for name, offset in (
        ("a", 0x1000),
        ("b", 0x6000),
        ("not_resident", 0xB000),
        ("missing_table", 0xF000),
        ("same_frame", 0x10000),
    ):
        config_path = f"test.{name}"
        context.config[f"{config_path}.memory_layer"] = "memory_layer"
        context.config[f"{config_path}.page_map_offset"] = offset
        layer = intel.LinuxIntel32e(context, config_path, name)
        context.add_layer(layer)
        layers[name] = layer

    return layers


def observation(pid, layer, address=VA):
    return proc.PageObservation(
        pid=pid,
        process=f"process-{pid}",
        address=address,
        resolution=proc.PageFrames.resolve_page(layer, address),
    )


class TestPageFrames:
    def test_shared_frame_is_confirmed_from_independent_page_tables(self):
        layers = build_process_layers()
        observations = [
            observation(100, layers["a"]),
            observation(101, layers["same_frame"]),
        ]
        assert all(
            item.resolution.mapping == proc.PageFrames.MAPPING_PRESENT
            for item in observations
        )
        assert observations[0].resolution.pfn == observations[1].resolution.pfn
        relation, _ = proc.PageFrames.classify_relation(observations)
        assert relation == proc.PageFrames.RELATION_SHARED

    def test_equal_content_does_not_make_separate_frames_shared(self):
        layers = build_process_layers()
        layers["a"].context.layers["memory_layer"].write(0xA000, b"A" * 0x1000)
        layers["a"].context.layers["memory_layer"].write(0x5000, b"A" * 0x1000)
        observations = [
            observation(100, layers["a"]),
            observation(101, layers["b"]),
        ]
        assert observations[0].resolution.pfn != observations[1].resolution.pfn
        relation, _ = proc.PageFrames.classify_relation(observations)
        assert relation == proc.PageFrames.RELATION_SPLIT

    def test_not_resident_page_is_never_shared(self):
        layers = build_process_layers()
        observations = [
            observation(100, layers["not_resident"]),
            observation(101, layers["not_resident"]),
        ]
        assert all(
            item.resolution.mapping == proc.PageFrames.MAPPING_NOT_RESIDENT
            for item in observations
        )
        relation, _ = proc.PageFrames.classify_relation(observations)
        assert relation == proc.PageFrames.RELATION_NOT_RESIDENT

    def test_missing_page_table_is_unconfirmed(self):
        layers = build_process_layers()
        observables = [
            observation(100, layers["a"]),
            observation(101, layers["missing_table"]),
        ]
        assert observables[1].resolution.mapping == (
            proc.PageFrames.MAPPING_MISSING_PAGE_TABLE
        )
        relation, detail = proc.PageFrames.classify_relation(observables)
        assert relation == proc.PageFrames.RELATION_UNCONFIRMED
        assert "1/2 resolved" in detail

    def test_process_not_present_in_new_image_is_not_backfilled(self):
        layers = build_process_layers()
        observations = [
            observation(100, layers["a"]),
            proc.PageObservation(
                pid=101,
                process="<not found>",
                address=VA,
                resolution=proc.PageResolution(
                    mapping=proc.PageFrames.MAPPING_PROCESS_NOT_FOUND,
                    detail="the PID is not present in this image",
                ),
            ),
        ]
        relation, _ = proc.PageFrames.classify_relation(observations)
        assert relation == proc.PageFrames.RELATION_UNCONFIRMED

    def test_unaligned_query_uses_the_containing_page(self):
        layers = build_process_layers()
        resolution = proc.PageFrames.resolve_page(layers["a"], VA + 0x123)
        assert resolution.mapping == proc.PageFrames.MAPPING_PRESENT
        assert resolution.physical_address == 0x5000
        assert resolution.pfn == 5

    def test_page_frames_does_not_need_process_memory_sections(self):
        layers = build_process_layers()

        class FakeMM:
            @staticmethod
            def is_readable():
                return True

            @staticmethod
            def get_vma_iter():
                raise AssertionError("PageFrames must not walk the VMA list")

        class FakeTask:
            pid = 100
            mm = FakeMM()

            @staticmethod
            def add_process_layer():
                return "a"

        plugin = object.__new__(proc.PageFrames)
        plugin._context = layers["a"].context
        plugin._task_name = lambda _: "fake"

        result = plugin._observe_page(100, FakeTask(), VA)
        assert result.resolution.mapping == proc.PageFrames.MAPPING_PRESENT
