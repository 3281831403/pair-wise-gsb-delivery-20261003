Added ``zipp.Reference`` and ``zipp.Path.reference()`` for saveable member
identities that explicitly separate archive source, archive generation, and
the duplicate-member locator (name, index, or header offset). ``zipp.Path``
equality and hashing keep their existing active-root semantics.
