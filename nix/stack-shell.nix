# Nix shell for `stack --nix` (stack.yaml): provides the C libraries and tools
# that the packages of this workspace link or run, plus the HASKOIN_TEST_*
# programs from this flake so `stack test --nix` runs against native /nix/store
# binaries without Podman.
{ ghc }:
let
  flake = builtins.getFlake "git+file://${toString ../.}?submodules=1";
  system = builtins.currentSystem;
  pkgs = flake.inputs.nixpkgs.legacyPackages.${system};
  p = flake.packages.${system};
  libs = [
    pkgs.secp256k1
    pkgs.zlib
  ];
in
pkgs.mkShell {
  name = "haskoin-stack";
  packages = [
    ghc
    pkgs.cacert
    pkgs.curl
    pkgs.openssl
    pkgs.perl
    pkgs.pkg-config
    pkgs.python3
    pkgs.git
    pkgs.bashInteractive
    pkgs.util-linux
  ]
  ++ libs
  ++ pkgs.lib.optional (pkgs.stdenv.hostPlatform.libc == "glibc") pkgs.glibcLocales;
  LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath libs;
  GIT_SSL_CAINFO = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
  LANG = "en_US.UTF-8";
  TESTBED_NO_SKIP = "1";
  HASKOIN_TEST_BITCOIND = "${p.bitcoind}/bin/bitcoind";
  HASKOIN_TEST_BITCOIN_CLI = "${p.bitcoind}/bin/bitcoin-cli";
  HASKOIN_TEST_BCHN = "${p.bitcoin-cash-node}/bin/bitcoind";
  HASKOIN_TEST_BCHN_CLI = "${p.bitcoin-cash-node}/bin/bitcoin-cli";
  HASKOIN_TEST_VALKEY = "${p.valkey}/bin/valkey-server";
  HASKOIN_TEST_OPENAPI_VALIDATOR = "${p.openapi-validator}/bin/openapi-validator";
}
