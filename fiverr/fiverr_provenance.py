"""v5's mutable row-audit layer is retired.
In v6 every entity has an observation_id foreign key. Read record_sources;
source, acquisition time and load time come from that immutable observation.
The old implementation is preserved under schema-checks/20261001-v6/code-v5.
"""
