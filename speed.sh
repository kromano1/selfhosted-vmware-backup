set -u
modprobe tcp_bbr; modprobe sch_netem; sysctl -q net.ipv4.tcp_allowed_congestion_control="reno cubic bbr"
ip netns add cli; ip link add va type veth peer name vb netns cli
ip addr add 10.99.0.1/24 dev va; ip link set va mtu 1400 up; ip -n cli addr add 10.99.0.2/24 dev vb; ip -n cli link set vb mtu 1400 up; ip -n cli link set lo up
mkdir -p /srv/far /srv/from /mnt/far; mount -t tmpfs -o size=4g none /srv/far; mount -t tmpfs -o size=2g none /srv/from
chmod 777 /srv/far; echo '/srv/far 10.99.0.0/24(rw,sync,no_subtree_check,no_root_squash,fsid=77)' >/etc/exports; exportfs -ra; systemctl restart nfs-server; sleep 2
for i in $(seq 0 15); do head -c 67108864 /dev/urandom >/srv/from/$i; done
line() { # one-way ms, loss %
  ip netns exec cli tc qdisc replace dev vb root netem delay $1ms loss $2% rate 900mbit limit 20000
  tc qdisc replace dev va root netem delay $1ms loss $2% rate 900mbit limit 20000; }
copy() { # streams
  local s=$(date +%s.%N) p=()
  for w in $(seq 0 $(($1-1))); do (for i in $(seq 0 15); do [ $((i % $1)) = $w ] && echo $i; done | rsync -t --ignore-times --partial-dir=.partial --files-from=- /srv/from/ /mnt/far/) & p+=($!); done; wait "${p[@]}"
  python3 -c "import time; print(round(1073.7/(time.time()-$s)),end=' MB/s  ')"; }
export -f copy
for l in "5 0" "5 0.005" "10 0.005" "10 0.02"; do line $l; echo "=== round trip $((2*${l% *})) ms, loss ${l#* }%"
 for cc in cubic bbr; do ip netns exec cli sysctl -q net.ipv4.tcp_congestion_control=$cc
  for o in "" ",nconnect=4" ",nconnect=8"; do
   nsenter --net=/run/netns/cli mount -t nfs -o "hard,noatime$o" 10.99.0.1:/srv/far /mnt/far || echo mount failed
   printf '%-6s %-12s ' $(ip netns exec cli sysctl -n net.ipv4.tcp_congestion_control) "${o:-plain}"
   for n in 1 4 8; do echo -n "$n streams: "; timeout 100 bash -c "copy $n" || echo -n "over 100 s  "; done; echo
   umount /mnt/far
  done; done; done
line 5 0; nsenter --net=/run/netns/cli mount -t nfs -o hard,noatime 10.99.0.1:/srv/far /mnt/far; grep 10.99 /proc/mounts
for d in $(seq 0 255); do mkdir -p /srv/far/p/$d; for f in $(seq 40); do : >/srv/far/p/$d/$f; done; done
echo "listing 10000 files"; time (rsync -r --list-only /mnt/far/p/ | wc -l)
