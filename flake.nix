{
  description = "Haskoin: every package of the project, its programs and its development shells";

  # The binary cache of the project (nix/binary-cache), offered to whoever
  # builds from this flake: the Haskell libraries that the flake compiles come
  # from it rather than being compiled. Nix takes these settings only from a
  # user that the machine trusts and who accepts them, or from nix.conf.
  nixConfig = {
    extra-substituters = [ "https://packages.haskoin.com/nix" ];
    extra-trusted-public-keys = [ "packages.haskoin.com-1:CAHD+6SfMfX9ecXXerqQDPUqBn/xLzjcTqecq9eI/eg=" ];
    # a cache that cannot be reached means a build, not a failure
    fallback = true;
  };

  # The packages are the submodules in repos/, so whoever names this flake asks
  # for them with `?submodules=1`. `inputs.self.submodules` would do it for them,
  # but Nix before 2.27 cannot read a flake that has it, and a build in a clone
  # would then silently leave out what was edited in repos/.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;
      # x86_64-linux is the one built, tested and served by the binary cache.
      # aarch64-linux is offered untested: its outputs evaluate.
      systems = [ "x86_64-linux" "aarch64-linux" ];
      perSystem = lib.genAttrs systems (system: import ./nix {
        inherit self nixpkgs system systems;
        pkgs = nixpkgs.legacyPackages.${system};
      });
      each = output: lib.mapAttrs (_: s: s.${output}) perSystem;
    in
    {
      # The programs and the libraries
      packages = each "packages";
      # Each package with its tests, and the checks of the store's pods
      checks = each "checks";
      # One shell for each package, by its name: `haskell-dev` uses them
      devShells = each "devShells";
      formatter = each "formatter";
      # imageOf REVISION: the image of haskoin-store's pods, as it is published
      lib = each "lib";

      # haskoin-store as an attribute of the user's nixpkgs
      overlays.default = final: _prev: {
        haskoin-store = self.packages.${final.stdenv.hostPlatform.system}.haskoin-store;
      };

      # haskoin-store, its node and Valkey as services of a NixOS machine
      nixosModules = {
        default = import ./nix/store/nixos-native.nix self;
        haskoin-store = self.nixosModules.default;
      };
    };
}
