# What sets each of our Haskell packages apart. The attribute is the name of
# the package, of its folder in repos/ and of its .cabal file.
#
#   library     the files that the library reads besides its package description and
#               LICENSE (relative to the folder of the package). A change of
#               any other file builds nothing again
#   tests       the files that the tests read besides those
#   cabalArgs   what cabal2nix cannot name, such as a C library
#   flags       GHC's flags in the released build besides -O2 (stack.yaml has
#               the same). A later flag wins, so "-O1" here undoes the -O2
#   testEnv     environment variables of the tests, set where Nix runs them
#               and in the development shell
#   checkEnv    more of them, only where Nix runs the tests
#   check       more changes to the build that runs the tests, for
#               haskell.lib.overrideCabal
#   program     true for a package that is installed for its programs
{ pkgs, programs }:
let
  inherit (pkgs) lib;

  # The nodes of the tests, which testbed finds in these variables: two have
  # the same name, so the PATH cannot hold both. Without the variables, as
  # under Stack, testbed gets the same programs from this flake with Podman.
  nodes = {
    HASKOIN_TEST_BITCOIND = "${programs.bitcoind}/bin/bitcoind";
    HASKOIN_TEST_BITCOIN_CLI = "${programs.bitcoind}/bin/bitcoin-cli";
    HASKOIN_TEST_BCHN = "${programs.bitcoin-cash-node}/bin/bitcoind";
    HASKOIN_TEST_BCHN_CLI = "${programs.bitcoin-cash-node}/bin/bitcoin-cli";
  };
in
{
  bytewise = {
    library = [ "src" ];
    tests = [ "test" "bench" ];
  };

  murmur3 = {
    library = [ "Data" ];
    tests = [ "test" ];
  };

  nqe = {
    library = [ "src" ];
    tests = [ "test" ];
    # Specialise the polymorphic message loops to their concrete monads
    flags = [ "-fspecialise-aggressively" "-fexpose-all-unfoldings" ];
  };

  statsd-rupp = {
    library = [ "src" ];
    tests = [ "test" ];
  };

  secp256k1-haskell = {
    # and the extra-doc-files: Cabal's haddock wants them
    library = [ "src" "cbits" "CHANGELOG.md" "README.md" ];
    tests = [ "test" ];
    # cabal2nix takes the C library libsecp256k1 for the Haskell package
    # secp256k1, an old binding: name the C library
    cabalArgs = { inherit (pkgs) secp256k1; };
  };

  sediment = {
    library = [ "src" "cbits" ];
    tests = [ "test" ];
  };

  testbed = {
    library = [ "src" "CHANGELOG.md" "README.md" ];
    tests = [ "test" ];
    # Some of its own tests need Podman, which a Nix build cannot have
    testEnv.TESTBED_NO_SKIP = "";
  };

  warpy = {
    library = [ "src" ];
    tests = [ "test" ];
    # The same program as that of haskoin-client, from warpy's own recipe
    testEnv.HASKOIN_TEST_OPENAPI_VALIDATOR =
      lib.getExe (pkgs.callPackage ../repos/warpy/test/openapi-validator/package.nix { });
    check = old: {
      testToolDepends = (old.testToolDepends or [ ]) ++ [ pkgs.python3 ];
    };
  };

  warpy-server = {
    library = [ "src" "data" ];
    tests = [ "test" ];
  };

  haskoin-core = {
    library = [ "src" "cbits" ];
    tests = [ "test" "data" ];
    testEnv = nodes;
    # The sandbox's loopback is its own: a node may take its default port
    checkEnv.HASKOIN_TEST_PRIVATE_LOOPBACK = "1";
  };

  haskoin-client = {
    library = [ "src" ];
    tests = [ "test" ];
    testEnv.HASKOIN_TEST_OPENAPI_VALIDATOR = "${programs.openapi-validator}/bin/openapi-validator";
  };

  haskoin-store = {
    program = true;
    library = [ "src" "app" "cbits" "integration" "tools" "README.md" "CHANGELOG.md" "docs/concurrency.md" ];
    # the test data, the tables of the documentation and the pods' files
    tests = [ "test" "docs/monitoring.md" "quadlet" "packaging/quadlet" "packaging/networks" ];
    # Specialise the polymorphic message loops to their concrete monads
    flags = [ "-fspecialise-aggressively" "-fexpose-all-unfoldings" ];
    testEnv = nodes // { HASKOIN_TEST_VALKEY = "${programs.valkey}/bin/valkey-server"; };
    # The suite splits slow-specs by group across OS processes (nix/parallel-hspec.py)
    # so `sequential $ aroundAll` worlds run concurrently instead of serializing on one
    # Hspec thread. Each worker gets its own TMPDIR and inherits -N4 -T -M4g -qg.
    check = old: {
      testToolDepends = (old.testToolDepends or [ ]) ++ [ pkgs.openssl pkgs.curl pkgs.python3 ];
      checkPhase = ''
        runHook preCheck
        python3 ${./parallel-hspec.py} \
          --jobs "$(( ''${NIX_BUILD_CORES:-4} * 2 ))" \
          --max-jobs 12 \
          --slow "Haskoin.Store.Integration" \
          --slow "Haskoin.Store.Mempool" \
          --slow "Haskoin.Store.NodeAxioms" \
          --slow "Haskoin.Store.Start" \
          --slow "Haskoin.Store.Fleet.Redis" \
          --slow "Haskoin.Store.SharedNode" \
          --slow "Haskoin.Store.MirrorNode" \
          --slow "Haskoin.Store.Mirror" \
          --slow "Haskoin.Store.Fleet.Keeping" \
          --slow "Haskoin.Store.Fleet.Atomic" \
          --slow "Haskoin.Store.Fleet.Cache" \
          --slow "Haskoin.Store.Bootstrap.Equal" \
          -- ./dist/build/spec/spec
        runHook postCheck
      '';
    };
  };

  haskoin-indexer = {
    program = true;
    library = [ "src" "app" "cbits" "README.md" "CHANGELOG.md" "docs" ];
    tests = [ "test" ];
    # The tests run the bitcoind that they find on the PATH, and take the lock
    # of a folder with util-linux's flock.
    check = old: {
      testToolDepends = (old.testToolDepends or [ ]) ++ [ programs.bitcoind pkgs.util-linux ];
      postPatch = (old.postPatch or "") + ''
        # The sandbox has no /var/tmp
        substituteInPlace test/Haskoin/Indexer/RegtestIndex.hs test/Haskoin/Indexer/Settled/ColdSpec.hs \
          --replace-fail 'mkdtemp "/var/tmp/' "mkdtemp \"$TMPDIR/"
      '';
      # The tests keep a cache in the home folder, which the sandbox lacks
      preCheck = (old.preCheck or "") + ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
      '';
    };
  };

  haskoin-wallet = {
    program = true;
    library = [ "src" "app" "Setup.hs" "fonts" "CHANGELOG.md" ];
    tests = [ "test" ];
    # hw gains nothing from -O2 (its stack.yaml)
    flags = [ "-O1" ];
    # The regtests run the nodes, Valkey and store of this flake, in the Nix
    # build and in the development shell
    testEnv = nodes // {
      HASKOIN_TEST_VALKEY = "${programs.valkey}/bin/valkey-server";
      HASKOIN_TEST_STORE = "${programs.haskoin-store}/bin/haskoin-store";
    };
    check = old: {
      # The bash that the build has of its own is not made for a terminal.
      # The tests of the indexer run the bitcoind on the PATH
      testToolDepends = (old.testToolDepends or [ ]) ++ [
        pkgs.bashInteractive
        programs.bitcoind
        pkgs.util-linux
        pkgs.python3
      ];
      # Split Workflow and Regtest groups across parallel OS processes (like haskell-dev)
      # so I/O-bound regtests do not bottleneck on --jobs=4.
      checkPhase = ''
        runHook preCheck
        python3 ${./parallel-hspec.py} \
          --jobs "$(( ''${NIX_BUILD_CORES:-4} * 2 ))" \
          --max-jobs 16 \
          --slow "*.Workflow.*" \
          --slow "*.Regtest.*" \
          -- ./dist/build/spec/spec
        runHook postCheck
      '';
      # The tests of the pager name programs where most systems have them
      postPatch = (old.postPatch or "") + ''
        substituteInPlace test/Haskoin/Wallet/Workflow/OutputSpec.hs \
          --replace-fail '"/usr/bin:/bin"' '"${pkgs.coreutils}/bin"'
      '';
      # The tests keep a cache in the home folder, which the sandbox lacks
      preCheck = (old.preCheck or "") + ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
      '';
    };
  };
}
