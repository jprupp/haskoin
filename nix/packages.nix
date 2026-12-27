# What sets each of our Haskell packages apart. The attribute is the name of
# the package, of its folder in repos/ and of its .cabal file.
#
#   library     the files that the library reads besides package.yaml and
#               LICENSE (relative to the folder of the package). A change of
#               any other file builds nothing again
#   tests       the files that the tests read besides those
#   cabalArgs   what cabal2nix cannot name, such as a C library
#   flags       GHC's flags in the released build besides -O2 (stack.yaml has
#               the same)
#   testEnv     environment variables of the tests, set where Nix runs them
#               and in the development shell
#   checkEnv    more of them, only where Nix runs the tests
#   check       more changes to the build that runs the tests, for
#               haskell.lib.overrideCabal
#
# haskoin-indexer and haskoin-wallet are not here: README.md says why.
{ pkgs, programs }:
let
  inherit (pkgs) lib;

  # The nodes that the tests start as plain processes (testbed's
  # Testbed.Process), each by its full path in the Nix store. With none of
  # them set, the tests run the same programs in Podman, fetched from this
  # flake.
  nodes = {
    HASKOIN_TEST_BITCOIND = "${programs.bitcoind}/bin/bitcoind";
    HASKOIN_TEST_BCHN = "${programs.bitcoin-cash-node}/bin/bitcoind";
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
    # The sandbox has no container engine, so the tests of containers are
    # pending there. The tests of plain processes run, with this Python.
    checkEnv = {
      TESTBED_NO_CONTAINERS = "1";
      TESTBED_PYTHON = "${pkgs.python3}/bin/python3";
    };
  };

  warpy = {
    library = [ "src" ];
    tests = [ "test" ];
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
    # ("Haskoin.Store.Services".inProcessOfItsOwn).
    check = old: {
      testToolDepends = (old.testToolDepends or [ ]) ++ [ pkgs.openssl pkgs.curl ];
      # a short folder: the Unix socket of a node's ZeroMQ lies five folders
      # below it, and such a path has at most 107 bytes
      preCheck = (old.preCheck or "") + ''
        export XDG_CACHE_HOME="$TMPDIR/c"
      '';
      testFlags = [ "--jobs=12" "+RTS" "-maxN12" "-M8g" "-RTS" ];
    };
  };
}
