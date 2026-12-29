# What sets each of our Haskell packages apart. The attribute is the name of
# the package, of its folder in repos/ and of its .cabal file.
#
#   library     the files that the library reads besides package.yaml and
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
    # The suite runs once, in one process: the examples are parallel
    # (test/Main.hs), and testFlags gives --jobs and the options of the
    # runtime: as many capabilities as the build machine has, up to 12, and
    # a heap limit for the whole process. The tests that measure or signal
    # the whole process run in a child process of their own
    # ("Haskoin.Store.OwnProcess").
    check = old: {
      testToolDepends = (old.testToolDepends or [ ]) ++ [ pkgs.openssl pkgs.curl ];
      testFlags = [ "--jobs=12" "+RTS" "-maxN12" "-M8g" "-RTS" ];
    };
  };

  haskoin-indexer = {
    program = true;
    library = [ "src" "app" "cbits" "README.md" "CHANGELOG.md" "docs" ];
    tests = [ "test" ];
    # The tests run the bitcoind that they find on the PATH, and take the lock
    # of a folder with util-linux's flock.
    #
    # They are written for an older haskoin-client, whose FleetHealth has no
    # generation. Once they are written for this one a replacement fails: drop
    # them all then.
    check = old: {
      testToolDepends = (old.testToolDepends or [ ]) ++ [ programs.bitcoind pkgs.util-linux ];
      postPatch = (old.postPatch or "") + ''
        substituteInPlace test/Haskoin/Indexer/StoreValues.hs --replace-fail \
          '(FleetHealth <$> arbitrary <*> arbitrary <*> arbitrary <*> arbitrary)' \
          '(FleetHealth <$> arbitrary <*> arbitrary <*> arbitrary <*> arbitrary <*> pure Nothing)'
        substituteInPlace test/Haskoin/Indexer/JsonRecordSpec.hs --replace-fail \
          'behind = n == 4}' 'behind = n == 4, generation = Nothing}'
        substituteInPlace test/data/json/written.txt \
          --replace-fail '"behind":false}' '"behind":false,"generation":null}' \
          --replace-fail '"behind":true}' '"behind":true,"generation":null}'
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
    # The regtests run the store of this flake. Not in the development shell,
    # which would then compile the store
    checkEnv = {
      inherit (nodes) HASKOIN_TEST_BITCOIND HASKOIN_TEST_BCHN;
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
      ];
      # The examples are parallel (test/Main.hs): most wait for the hw, the
      # nodes and the stores that they start
      testFlags = [ "--jobs=12" ];
      # The tests of the pager name programs where most systems have them
      postPatch = (old.postPatch or "") + ''
        substituteInPlace test/Haskoin/Wallet/Workflow/OutputSpec.hs \
          --replace-fail '"/usr/bin:/bin"' '"${pkgs.coreutils}/bin"'
        # One runs a shell without a PATH, which finds nothing by itself here
        substituteInPlace test/Haskoin/Wallet/HwTestUtils.hs \
          --replace-fail 'exec bash --norc' 'exec ${pkgs.bashInteractive}/bin/bash --norc' \
          --replace-fail '$(tty)' '$(${pkgs.coreutils}/bin/tty)'
      '';
      # The tests keep a cache in the home folder, which the sandbox lacks
      preCheck = (old.preCheck or "") + ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
      '';
    };
  };
}
