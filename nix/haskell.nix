# Our Haskell packages, built with nixpkgs' own Haskell set.
#
# There is one set, so every package is built against the others as they are in
# repos/. In it are the libraries, without their tests: a change of a test of
# haskoin-core then builds nothing of what depends on haskoin-core. The tests
# of a package run in a second build of it, which `checks` holds and which its
# development shell takes its dependencies from.
#
# Gives:
#   libraries     each library, by the name of the package
#   checks        each package built with its tests, which that build runs
#   devShells     the shell of each package: what `haskell-dev` runs Cabal in
#   programs      the programs of haskoin-store, haskoin-indexer and
#                 haskoin-wallet as they are released, each built with its
#                 tests
#   storeQuick    the same at nixpkgs' -O1: a fraction of the time to build,
#                 for a change tried out
{ pkgs, programs }:
let
  inherit (pkgs) lib;
  inherit (lib) fileset;
  hl = pkgs.haskell.lib.compose;

  packages = import ./packages.nix {
    inherit pkgs;
    # The tests of haskoin-wallet run our store
    programs = programs // { inherit (ourPrograms) haskoin-store; };
  };
  hackage = import ./hackage.nix { inherit hl; };

  defaults = {
    cabalArgs = { };
    flags = [ ];
    testEnv = { };
    checkEnv = { };
    check = _old: { };
  };

  # Include only the files listed for this build, the licence and the package
  # description. Prefer the tracked .cabal file, falling back to package.yaml.
  sourceOf = name: files:
    let
      folder = ../repos + "/${name}";
      # Without the submodules, repos/NAME is an empty folder
      root = if builtins.pathExists (folder + "/LICENSE") then folder else throw
        "repos/${name} is empty: name the flake with its submodules, as in `nix build \"git+file://$PWD?submodules=1#${name}\"`";
      cabalFile = root + "/${name}.cabal";
      packageFile = if builtins.pathExists cabalFile then cabalFile else root + "/package.yaml";
    in
    fileset.toSource {
      inherit root;
      fileset = fileset.unions ([ packageFile (root + "/LICENSE") ] ++ map (file: root + "/${file}") files);
    };

  # A test that lacks its program is skipped by default. Here every program is
  # given, so a skipped one would hide a mistake.
  noSkip = { TESTBED_NO_SKIP = "1"; };

  exports = env: lib.concatStrings
    (lib.mapAttrsToList (name: value: "export ${name}=${lib.escapeShellArg value}\n") env);

  # haskoin-store is a program: nothing depends on its library
  libraryOverlay = final: _prev: lib.mapAttrs
    (name: package: hl.dontCheck
      (final.callCabal2nix name (sourceOf name package.library) (package.cabalArgs or { })))
    (removeAttrs packages [ "haskoin-store" ]);

  hs = pkgs.haskellPackages.extend (lib.composeExtensions hackage libraryOverlay);

  # A package of the set `set` with its tests, which run in its check phase
  # with the variables that tell them where their programs are
  tested = set: name:
    let
      package = defaults // packages.${name};
      base = hl.disableLibraryProfiling (hl.dontHaddock (
        set.callCabal2nix name (sourceOf name (package.library ++ package.tests)) package.cabalArgs
      ));
      withEnv = hl.overrideCabal (old: {
        preCheck = (old.preCheck or "") + exports (noSkip // package.testEnv // package.checkEnv);
      }) base;
    in
    hl.overrideCabal package.check withEnv;

  # The set of the released programs: the flags of stack.yaml on the packages
  # that this flake compiles anyway, which are ours and those of hackage.nix.
  # Every other library comes from the public cache, at nixpkgs' -O1.
  optimise = flags: hl.appendConfigureFlags (map (flag: "--ghc-option=${flag}") ([ "-O2" ] ++ flags));
  flagsOf = name: packages.${name}.flags or [ ];
  released = hs.extend (final: prev:
    lib.mapAttrs (name: _: optimise (flagsOf name) prev.${name})
      (hackage final prev // removeAttrs packages [ "haskoin-store" ]));

  # Cabal's configuration in the shells names no Hackage, so Cabal downloads
  # nothing. Its one repository is a folder of the Nix store with the source of
  # hspec-discover, the build tool of the tests, which Cabal builds itself.
  cabalRepository = pkgs.runCommand "cabal-repository" { nativeBuildInputs = [ pkgs.cabal-install ]; } ''
    mkdir "$out"
    cp ${hs.hspec-discover.src} "$out/hspec-discover-${hs.hspec-discover.version}.tar.gz"
    # Cabal writes the cache of the folder at its first use: here, while it can
    export HOME="$TMPDIR"
    printf 'repository nix-store\n  url: file+noindex://%s\n' "$out" > "$HOME/config"
    cabal --config-file="$HOME/config" list --simple-output > /dev/null
    test -e "$out/noindex.cache"
  '';
  cabalConfig = pkgs.writeText "cabal.config" ''
    repository nix-store
      url: file+noindex://${cabalRepository}
  '';

  shellOf = name: hs.shellFor {
    packages = _: [ (tested hs name) ];
    nativeBuildInputs = [ pkgs.cabal-install pkgs.hpack ];
    shellHook = exports (noSkip // (packages.${name}.testEnv or { }) // { CABAL_CONFIG = "${cabalConfig}"; });
  };

  programNames = lib.attrNames (lib.filterAttrs (_: package: package.program or false) packages);
  # Optimise shipped library and executable stanzas at -O2 (+ package flags), leaving
  # test suites and helper libraries at -O0 so huge Hspec suites compile fast without
  # changing a single compiler flag of the released binaries.
  optimiseShipped = flags: drv:
    let optFlags = lib.concatStringsSep " " ([ "-O2" ] ++ flags);
    in hl.overrideCabal (old: {
      configureFlags = (old.configureFlags or [ ]) ++ [ "--disable-optimization" ];
      postPatch = (old.postPatch or "") + ''
        for f in *.cabal; do
          awk -v opts=${lib.escapeShellArg optFlags} '
            /^library[[:space:]]*$/ || /^executable[[:space:]]/ { ship=1; print; next }
            /^[^[:space:]]/ { ship=0; print; next }
            ship && /^  ghc-options:/ { print $0 " " opts; next }
            { print }
          ' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
        done
      '';
    }) drv;
  releasedPrograms = lib.genAttrs programNames (name:
    let opt = if name == "haskoin-indexer" then optimise else optimiseShipped;
    in opt (flagsOf name) (tested released name));
  # the programs alone, without the library and with no reference to GHC
  ourPrograms = lib.mapAttrs (name: drv:
    (hl.justStaticExecutables drv).overrideAttrs (old: {
      meta = (old.meta or { }) // lib.optionalAttrs (name == "haskoin-store") {
        mainProgram = "haskoin-store";
      };
    })
  ) releasedPrograms;
in
{
  libraries = lib.mapAttrs (name: _: hs.${name}) (removeAttrs packages programNames);
  # The store that is released is the one that is tested. haskoin-indexer and
  # haskoin-wallet are not among the checks, as they hold back no change of the
  # others (merge-feature skill): building one of them runs its tests.
  checks = lib.mapAttrs (name: _: tested hs name) (removeAttrs packages [ "haskoin-indexer" "haskoin-wallet" ])
    // { inherit (ourPrograms) haskoin-store; };
  devShells = lib.mapAttrs (name: _: shellOf name) packages;
  programs = ourPrograms;
  storeQuick = hl.justStaticExecutables (tested hs "haskoin-store");
}
