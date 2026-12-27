# The outputs of the flake for one system. The parts:
#
#   packages.nix  what sets each of our Haskell packages apart
#   hackage.nix   the packages of Hackage that nixpkgs lacks or has too old
#   haskell.nix   the one set of Haskell packages, and each package's tests
#                 and development shell, made from those two
#   nodes/        Bitcoin Core and Bitcoin Cash Node
#   store/        the pods, the native services and the NixOS module of
#                 haskoin-store
#
# The programs that the tests run (`programs`) read nothing of repos/, but for
# the files that tools/openapi-validator.nix names: the tests copy flake.nix,
# flake.lock and nix/ alone when they have Nix fetch them in a container.
{ self, nixpkgs, system, systems, pkgs }:
let
  inherit (pkgs) lib;

  # The nodes and the tools that the tests of the packages run
  programs = {
    bitcoind = pkgs.callPackage ./nodes/bitcoind.nix { };
    bitcoin-cash-node = pkgs.callPackage ./nodes/bitcoin-cash-node.nix { };
    openapi-validator = pkgs.callPackage ./tools/openapi-validator.nix { };
    inherit (pkgs) valkey openssl curl coreutils;
  };

  haskell = import ./haskell.nix { inherit pkgs programs; };

  store = import ./store {
    inherit self nixpkgs system systems pkgs haskell;
    inherit (programs) bitcoind bitcoin-cash-node;
  };
in
{
  packages = haskell.libraries // programs // store.packages // { default = store.packages.haskoin-store; };
  checks = haskell.checks // store.checks;
  inherit (haskell) devShells;
  inherit (store) lib;
  formatter = pkgs.nixfmt;
}
