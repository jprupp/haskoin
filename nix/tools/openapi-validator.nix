# The validator of the OpenAPI file of haskoin-store, which the tests of
# haskoin-client run once on each file (testbed's Testbed.Tool): the script
# and the schemas that it reads, at the paths it expects of one another, run
# by a Python with the packages it imports. It is all in the binary cache of
# nixpkgs but this wrapper.
#
# The tests copy the files of `source` with the flake: a file added here is
# added to test/TestFlake.hs of haskoin-client.
{ lib, python3, runCommand, runtimeShell }:
let
  client = ../../repos/haskoin-client;
  source = lib.fileset.toSource {
    root = client;
    fileset = lib.fileset.unions [
      (client + "/scripts/validate-openapi.py")
      (client + "/test/data/oas-3.1-dialect-base.json")
      (client + "/test/data/oas-3.1-meta-base.json")
      (client + "/test/data/oas-3.1-schema-base.json")
      (client + "/test/data/oas-3.1-schema.json")
    ];
  };
  python = python3.withPackages (ps: [ ps.jsonschema ps.referencing ]);
in
runCommand "openapi-validator" { } ''
  mkdir -p "$out/bin" "$out/share/openapi"
  cp -r ${source}/scripts ${source}/test "$out/share/openapi"
  cat > "$out/bin/openapi-validator" <<EOF
  #!${runtimeShell}
  exec ${python}/bin/python3 -I "$out/share/openapi/scripts/validate-openapi.py" "\$@"
  EOF
  chmod +x "$out/bin/openapi-validator"
''
