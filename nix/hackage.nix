# The packages of Hackage that nixpkgs lacks, or has at a version that ours
# cannot use, each with its reason. stack.yaml's snapshot has them already.
#
# The versions come from Hackage by the hash of the release archive: the copy
# of Hackage's index in nixpkgs is older than some of them.
{ hl }:
final: prev:
let
  hackage = pkg: ver: sha256: final.callHackageDirect { inherit pkg ver sha256; } { };
  # A revision of Hackage replaces the package's .cabal, often to widen its
  # bounds; the hash is that of the revised .cabal.
  revised = revision: cabal: hl.overrideCabal { inherit revision; editedCabalFile = cabal; };
in
{
  # 0.1.4 and later is what haskoin-store needs: nixpkgs has 0.1.2
  recv = hl.dontCheck (hackage "recv" "0.1.4"
    "sha256-IdWyTARIC0o8jdPihho1RxRZmNNr1svrgJ7cSEOjDIE=");
  # 0.4 and later is what haskoin-store needs: nixpkgs has 0.3.2, whose timer
  # edits queue up under load. Warp and its chain below are the versions that
  # accept 0.4 (network-run 0.6.0 takes it from its revision 2 only).
  time-manager = hackage "time-manager" "0.4.2"
    "sha256-tbSqIQWrhEh6rYaKqyRugRNpaBlDkE5xq1/QRLEfIo8=";
  # three tests of warp call curl, which its build lacks
  warp = hl.dontCheck (hackage "warp" "3.4.17"
    "sha256-J6uZtwoJ25G9aJ6IRKu1+Z/m5+4EoI/ZMEtLOScwaCs=");
  network-run = revised "2" "7ab437ee06b989bd8f1db52d8f8d0364001c26d6cfee047c9ac42664964b64ff"
    (hackage "network-run" "0.6.0" "sha256-1XUy8niuPIdjgoEyx7r9ruAE0EKK9GfjSVygLwUsOP8=");
  http2 = hackage "http2" "5.4.9"
    "sha256-mwfT7tLhlLccNe3MRKn/6sJ2MmGogf+7GpT1ntFGAZg=";
  http-semantics = hackage "http-semantics" "0.4.2"
    "sha256-S/14+gi+H4KTZEAKrx8TJgZgZHgsnFvDbYLG97J1xXs=";
  # http-semantics 0.4.2 needs network >= 3.2.10; nixpkgs has 3.2.9
  network = hackage "network" "3.2.12.0"
    "sha256-OLWecRLDgqq9CmlS8XVnNtx/7bU0XWKIVRG8hJFunyQ=";
  # rebuilt because network is: three tests of TLS 1.3 session resumption
  # (PSK, 0-RTT) failed in one of two runs, randomised
  tls = hl.dontCheck prev.tls;
  # haskoin-wallet needs 0.9.12: nixpkgs has 0.9.11
  qrcode-core = hackage "qrcode-core" "0.9.12"
    "sha256-ns7JOySaWet++x5XpjxUGhIli1YuooJrq7zrLYlKJsY=";
  # with the SQLite that it carries, as Stack builds it, in place of that of
  # nixpkgs: another version plans the queries of haskoin-wallet in other ways
  persistent-sqlite = hl.overrideCabal {
    configureFlags = [ "-f-systemlib" ];
    librarySystemDepends = [ ];
  } prev.persistent-sqlite;
  # its tests want the MySQL binding, which nixpkgs marks as broken
  esqueleto = hl.dontCheck prev.esqueleto;
}
