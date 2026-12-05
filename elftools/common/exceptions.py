#-------------------------------------------------------------------------------
# elftools: common/exceptions.py
#
# Exception classes for elftools
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
class ELFError(Exception):
    pass

class ELFRelocationError(ELFError):
    pass

class ELFParseError(ELFError):
    pass

class ELFCompressionError(ELFError):
    pass

class ELFGroupError(ELFError):
    """ Invalid COMDAT group (SHT_GROUP) declaration.

        The indices involved in the offending association are kept on the
        exception so callers can review them: group_index is the index of
        the SHT_GROUP section, member_index is the group record that could
        not be resolved (None when not applicable).
    """
    def __init__(self, message, group_index=None, member_index=None):
        super().__init__(message)
        self.group_index = group_index
        self.member_index = member_index

class DWARFError(Exception):
    pass
