# frozen_string_literal: true

# A stand-in for one Redis::Distributed ring node that records every HIMPORT command it
# receives, instead of talking to a server. Two instances therefore give two real,
# independently inspectable command logs — one per physical connection — which is exactly
# what the fieldset rotation protocol has to keep consistent.
#
# Behaviour knobs:
# - #reject_prepare!(name): the next PREPARE of that generated fieldset raises a
#   Redis::CommandError, modelling node B refusing a new layout (a duplicate field, a value
#   count rule, an ACL denial, ...).
# - #replace_connection!: bumps the connection key, modelling a reconnect/failover: every
#   previously prepared fieldset is gone, so any acknowledgement bound to the old connection
#   can no longer be borrowed.
class HimportFakeNode
  attr_reader :id, :commands, :fieldsets

  def initialize(id)
    @id = id
    @commands = []
    # Concrete fieldset name => ordered field list, i.e. the server-side session state.
    @fieldsets = {}
    # Concrete fieldset names whose next PREPARE must fail.
    @reject = []
    @connection_key = 0
  end

  # Identity of the current physical connection. Bumped by #replace_connection!, so the
  # rotation coordinator can tell an acknowledgement that still lands on this session from
  # one that predates a reconnect.
  def himport_connection_key
    [id, @connection_key]
  end

  def replace_connection!
    @connection_key += 1
    @fieldsets.clear
    self
  end

  def reject_prepare!(concrete_name)
    @reject << concrete_name
    self
  end

  def himport_prepare(concrete_name, fields)
    fields = Array(fields).flatten(1)
    @commands << [:prepare, concrete_name, fields.dup]
    if @reject.delete(concrete_name)
      raise Redis::CommandError, "ERR rejected fieldset #{concrete_name}"
    end

    @fieldsets[concrete_name] = fields.dup.freeze
    "OK"
  end

  def himport_set(key, concrete_name, values)
    # The Distributed wrapper passes the splat values as a single nested array argument;
    # flatten one level to recover the positional value list the caller sent.
    values = Array(values).flatten(1)
    fields = @fieldsets.fetch(concrete_name) do
      raise Redis::CommandError, "ERR no such fieldset #{concrete_name}"
    end
    unless fields.length == values.length
      raise Redis::CommandError, "ERR value count does not match fieldset"
    end

    @commands << [:set, key, concrete_name, fields.zip(values).to_h]
    "OK"
  end

  def himport_discard(concrete_name)
    @commands << [:discard, concrete_name]
    @fieldsets.delete(concrete_name) ? 1 : 0
  end

  def himport_discard_all
    @commands << [:discard_all]
    removed = @fieldsets.size
    @fieldsets.clear
    removed
  end

  # Command log filtered down to SETs, as [key, concrete_fieldset, paired_hash].
  def set_commands
    @commands.select { |command| command.first == :set }
  end

  # Command log filtered down to PREPAREs, as [concrete_fieldset, fields].
  def prepare_commands
    @commands.select { |command| command.first == :prepare }
             .map { |(_, name, fields)| [name, fields] }
  end
end
