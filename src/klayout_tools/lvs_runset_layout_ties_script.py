"""The Ruby half of ``hints.layout_short_nets`` on the ``klayout-runset``
engine (issues #11557, #12166): the part of the comparison wrapper's
``compare`` that resolves and applies the layout ties.
:mod:`klayout_tools.lvs_runset_layout_ties` writes its input, fills in the two
file names and grades the record it leaves.
"""

from __future__ import annotations

#: The body of the comparison wrapper's ``compare``: run before the foundry
#: compare, with ``%(input)s`` and ``%(record)s`` the two file names above.
#: Nets are compared by ``cluster_id`` -- the Ruby binding compares wrapper
#: objects, not the nets they hold. A name carried by two nets of one circuit
#: is left to the compare and recorded, not guessed.
LAYOUT_TIES_SECTION = """  ties = JSON.parse(File.read(%(input)s))
  selectors = ties["taps"] || []
  applied = []
  failed = []
  resolved = []
  # The two distinct nets a tap device joins, or nil.
  ends = lambda do |device|
    cls = device.device_class
    next nil unless cls.is_a?(RBA::DeviceClassResistor) &&
      cls.terminal_definitions.size == 2
    nets = cls.terminal_definitions.map { |t| device.net_for_terminal(t.id) }
    next nil unless nets.all? { |n| !n.nil? }
    next nil if nets[0].cluster_id == nets[1].cluster_id
    nets
  end
  # Which names the netlist carries, read before any join folds a body net.
  seen = {}
  netlist.each_circuit do |circuit|
    (ties["pairs"].flatten + selectors.map { |s| s["rail"] }).each do |name|
      seen[name] = true unless circuit.net_by_name(name).nil?
    end
  end
  ties["pairs"].each do |pair|
    pair.each do |name|
      failed << [nil, pair, "net_not_found", name] unless seen[name]
    end
  end
  selectors.each do |selector|
    name = selector["rail"]
    failed << [nil, selector, "net_not_found", name] unless seen[name]
  end
  netlist.each_circuit do |circuit|
    # Every tie is resolved against the netlist as extracted, before any join:
    # [rail, body, members, tap class, or nil for every class].
    found_ties = []
    ties["pairs"].each do |pair|
      found = pair.map { |name| circuit.nets_by_name(name) }
      if found.any? { |nets| nets.size != 1 }
        if found.any? { |nets| nets.size > 1 }
          failed << [circuit.name, pair, "ambiguous_layout_net"]
        end
        next
      end
      found_ties << [found[0][0], found[1][0], pair, nil]
    end
    selectors.each_with_index do |selector, index|
      rails = circuit.nets_by_name(selector["rail"])
      if rails.size != 1
        if rails.size > 1
          failed << [circuit.name, selector, "ambiguous_layout_net"]
        end
        next
      end
      rail = rails[0]
      wanted = selector["device_class"]
      bodies = {}
      circuit.each_device do |device|
        next unless device.device_class.name.casecmp?(wanted)
        nets = ends.call(device)
        next if nets.nil?
        here = nets.index { |n| n.cluster_id == rail.cluster_id }
        next if here.nil?
        body = nets[1 - here]
        bodies[body.cluster_id] = body
      end
      resolved << index unless bodies.empty?
      bodies.keys.sort.each do |id|
        members = [selector["rail"], bodies[id].expanded_name]
        found_ties << [rail, bodies[id], members, wanted]
      end
    end
    # One tie per (rail, body); a named pair covers every tap class.
    merged = {}
    found_ties.each do |rail, body, members, only|
      tie = (merged[[rail.cluster_id, body.cluster_id]] ||=
        {"rail" => rail, "body" => body, "members" => members, "only" => []})
      only.nil? ? tie["any"] = true : tie["only"] << only.downcase
    end
    # A body net of two rails, or a net that is both a rail and a body, would
    # make the result depend on the order of the ties: apply none here.
    rails = merged.keys.map { |key| key[0] }
    bodies = merged.keys.map { |key| key[1] }
    clash = merged.keys.find do |key|
      bodies.count(key[1]) > 1 || rails.include?(key[1])
    end
    unless clash.nil?
      failed << [circuit.name, merged[clash]["members"], "conflicting_ties"]
      next
    end
    merged.values.each do |tie|
      rail = tie["rail"]
      body = tie["body"]
      members = tie["members"]
      ids = [rail.cluster_id, body.cluster_id]
      bridges = []
      circuit.each_device do |device|
        nets = ends.call(device)
        next if nets.nil?
        next unless nets.all? { |n| ids.include?(n.cluster_id) }
        name = device.device_class.name
        next unless tie["any"] || tie["only"].include?(name.downcase)
        bridges << [device, name]
      end
      if bridges.empty?
        failed << [circuit.name, members, "no_tap_device"]
        next
      end
      taps = {}
      bridges.each do |device, name|
        circuit.remove_device(device)
        taps[name] = (taps[name] || 0) + 1
      end
      circuit.join_nets(rail, body)
      rail.name = members[0]
      rail.each_pin do |ref|
        pin = ref.pin
        circuit.rename_pin(pin.id, members[0]) if pin.name != members[0]
      end
      applied << [circuit.name, members, taps]
    end
  end
  record = {"applied" => applied, "failed" => failed, "resolved" => resolved}
  File.write(%(record)s, JSON.generate(record))
"""
