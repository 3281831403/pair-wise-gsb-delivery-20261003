import logging

import flit_core.wheel as core_wheel

log = logging.getLogger(__name__)

def make_wheel_in(ini_path, wheel_directory, editable=False,
                  metadata_directory=None):
    return core_wheel.make_wheel_in(
        ini_path, wheel_directory, editable,
        metadata_directory=metadata_directory,
    )

class WheelBuilder(core_wheel.WheelBuilder):
    pass
