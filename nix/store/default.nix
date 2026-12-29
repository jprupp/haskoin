# What the flake offers of haskoin-store besides its Haskell package: the
# programs with what nixpkgs' tools read of them, the image and the files of its
# pods, the files of its native services, and the checks of all of these.
#
# The files are generated from settings.nix, and repos/haskoin-store keeps a
# copy of each (scripts/generate-quadlet writes them): the checks compare the
# two. pod.md and nix.md of its docs/ explain them.
{ self, nixpkgs, system, systems, pkgs, haskell, bitcoind, bitcoin-cash-node }:
let
  inherit (pkgs) lib;
  inherit (lib) fileset;

  repository = ../../repos/haskoin-store;

  # Some of the folders and files of the repository, with their paths
  part = files: fileset.toSource {
    root = repository;
    fileset = fileset.unions (map (file: repository + "/${file}") files);
  };
  # One folder of the repository, as the root of the source
  folder = name: fileset.toSource {
    root = repository + "/${name}";
    fileset = repository + "/${name}";
  };

  # What nix run, lib.getExe and the tools of nixpkgs read of a package. The
  # hash of a derivation does not hold it: nothing is built again.
  withMeta = description: drv: drv.overrideAttrs (old: {
    meta = (old.meta or { }) // {
      inherit description;
      mainProgram = "haskoin-store";
      license = lib.licenses.mit;
      platforms = systems;
      homepage = "https://github.com/jprupp/haskoin-store";
    };
  });
  haskoin-store = withMeta "Bitcoin and Bitcoin Cash block and address index with an HTTP API"
    haskell.programs.haskoin-store;
  haskoin-store-O1 = withMeta "haskoin-store at nixpkgs' -O1, for a change tried out" haskell.storeQuick;

  settings = pkgs.callPackage ./settings.nix { };
  quadlet = pkgs.callPackage ./quadlet.nix { inherit settings; };
  native = pkgs.callPackage ./native.nix {
    inherit settings;
    nodeVersions = { btc = bitcoind.version; bch = bitcoin-cash-node.version; };
  };
  # The image, with the commit of haskoin-store in its label `revision`:
  # scripts/install-pod fetches the pod's files of that commit. A flake does not
  # know the commits of its submodules, so whoever publishes an image gives it.
  imageOf = revision: pkgs.callPackage ./image.nix {
    inherit settings haskoin-store bitcoind bitcoin-cash-node revision;
  };
  image = imageOf "unknown";

  quadletSource = folder "quadlet";
  # one haskoin-store-quadlet-NET.tar.gz each, from the files kept in
  # quadlet/NET/: always the same bytes for the same files
  quadlet-tarballs = pkgs.runCommand "haskoin-store-quadlet-tarballs" { } (
    lib.concatMapStrings (net: ''
      mkdir -p $out work/haskoin-store-quadlet-${net}
      cp ${quadletSource}/${net}/* work/haskoin-store-quadlet-${net}/
      chmod 755 work/haskoin-store-quadlet-${net} && chmod 644 work/haskoin-store-quadlet-${net}/*
      tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
        -C work -cf - haskoin-store-quadlet-${net} | gzip -9n > $out/haskoin-store-quadlet-${net}.tar.gz
    '') (lib.attrNames settings.networks));

  # The pods are for x86-64 only
  onlyX86 = lib.optionalAttrs (system == "x86_64-linux");

  pods = onlyX86 {
    inherit image quadlet-tarballs;
    quadlet = quadlet.folder;
    packaged-quadlet = quadlet.packagedFolder;
    coreos-butane-examples = quadlet.butaneFolder;
    microos-combustion-examples = quadlet.combustionFolder;
    native-files = native.folder;
    # The driver of a test that runs the NixOS module in a virtual machine:
    # `scripts/release-tests nixos-native` of haskoin-store runs it
    nixos-native-driver = (import ./nixos-native-test.nix { inherit self nixpkgs pkgs bitcoind; }).driver;
  };

  # the derivations alone: callPackage adds override functions too
  podChecks = onlyX86 (lib.filterAttrs (_: lib.isDerivation) (pkgs.callPackage ./pod-checks.nix {
    inherit quadlet image;
    tarballs = quadlet-tarballs;
    inherit (settings) networks;
    source = quadletSource;
    packagedSource = folder "packaging/quadlet";
    # packaging/ but its units
    packagingScripts = fileset.toSource {
      root = repository + "/packaging";
      fileset = fileset.difference (repository + "/packaging") (repository + "/packaging/quadlet");
    };
    coreosSource = folder "coreos";
    microosSource = folder "microos";
    installer = part [ "scripts/install-pod" "scripts/install-pod.d" "packaging/networks" ];
    nativeFolder = native.folder;
    nativeSource = folder "native";
    nativeInstaller = part [ "scripts/install-native" "scripts/install-native.d" "native" ];
  }));

  # The NixOS module on a machine with all six networks enabled and the
  # firewall opened, by evaluation alone: nothing is built, the check fails if
  # an assertion of the module does.
  machine = nixpkgs.lib.nixosSystem {
    inherit system;
    modules = [
      self.nixosModules.default
      {
        services.haskoin-store = {
          openFirewall = true;
          networks = lib.genAttrs [ "btc" "bch" "btctest4" "bchtest4" "btcreg" "bchreg" ] (_: { enable = true; });
        };
        boot.loader.grub.enable = false;
        fileSystems."/" = { device = "none"; fsType = "tmpfs"; };
        system.stateVersion = "26.11";
      }
    ];
  };
  nixos-module-eval =
    let
      failed = map (a: a.message) (lib.filter (a: !a.assertion) machine.config.assertions);
      services = lib.filter (lib.hasPrefix "haskoin-") (lib.attrNames machine.config.systemd.services);
      ports = lib.sort lib.lessThan machine.config.networking.firewall.allowedTCPPorts;
    in
    assert lib.assertMsg (failed == [ ]) (lib.concatStringsSep "; " failed);
    assert lib.assertMsg (lib.length services == 18) "18 services expected";
    # P2P and HTTP of the four public networks; no RPC, no regtest
    assert lib.assertMsg (ports == [ 3000 3001 3002 3003 8333 8433 28333 48333 ]) "unexpected firewall ports";
    pkgs.runCommand "nixos-module-eval" { } "echo ok > $out";
in
{
  packages = { inherit haskoin-store haskoin-store-O1; } // pods;
  checks = { inherit nixos-module-eval; } // podChecks;
  lib = onlyX86 { inherit imageOf; };
}
