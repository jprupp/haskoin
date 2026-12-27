# The address and the public key of the binary cache: the lines "url ADDRESS" and
# "key KEY" of nix/binary-cache, which is their one home.
{ lib }:

let
  lines = lib.splitString "\n" (builtins.readFile ../binary-cache);
  matches = builtins.filter (m: m != null) (map (builtins.match "(url|key) +([^ ]+) *") lines);
  fields = builtins.listToAttrs (map (m: lib.nameValuePair (lib.head m) (lib.last m)) matches);
  field = name: fields.${name} or (throw "nix/binary-cache has no line ${name}");
in
{ url = field "url"; key = field "key"; }
