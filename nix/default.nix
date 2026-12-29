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
# The tests of Stack and Cabal take the nodes from this flake too, through
# testbed and Podman, at the commit that each package names in its tests.
{ self, nixpkgs, system, systems, pkgs }:
let
  inherit (pkgs) lib;

  # The nodes and the tools that the tests of the packages run
  programs = {
    bitcoind = pkgs.callPackage ./nodes/bitcoind.nix { };
    bitcoin-cash-node = pkgs.callPackage ./nodes/bitcoin-cash-node.nix { };
    openapi-validator = pkgs.callPackage
      ../repos/haskoin-client/test/openapi-validator/package.nix { };
    inherit (pkgs) valkey openssl curl;
  };

  haskell = import ./haskell.nix { inherit pkgs programs; };

  store = import ./store {
    inherit self nixpkgs system systems pkgs haskell;
    inherit (programs) bitcoind bitcoin-cash-node;
  };
in
{
  packages = haskell.libraries // haskell.programs // programs // store.packages // {
    default = store.packages.haskoin-store;
  };
  checks = haskell.checks // store.checks;
  inherit (haskell) devShells;
  inherit (store) lib;
  formatter = pkgs.nixfmt;
}
