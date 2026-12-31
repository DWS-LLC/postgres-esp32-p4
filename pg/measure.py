"""Time signed queries on one verified board. Use a separate, volatile table."""
import argparse
from statistics import median
import secrets
from check import BOARDS, local, p4, require, status

N = 1024


def workload(query, measure, table):
    require(query(f"CREATE TABLE {table} (id int, value int)")["command"] == "CREATE TABLE", "create")
    try:
        for start in range(0, N, 32):
            rows = ",".join(f"({i},{i*i})" for i in range(start, start+32))
            require(query(f"INSERT INTO {table} VALUES {rows}")["affected"] == 32, "batch insert")
        measure("SELECT 6*7 AS answer", [[42]])
        measure(f"SELECT count(*),sum(value),min(id),max(id) FROM {table}",
                [[N, sum(i*i for i in range(N)), 0, N-1]])
        measure(f"SELECT id,value FROM {table} WHERE id%2=0 ORDER BY value DESC LIMIT 3",
                [[i,i*i] for i in [1022,1020,1018]])
        measure(f"SELECT id%4 AS k, sum(value) AS s FROM {table} GROUP BY k ORDER BY k",
                [[i, sum(x*x for x in range(i, N, 4))] for i in range(4)])
    finally:
        require(query(f"DROP TABLE {table}")["command"] == "DROP TABLE", "drop")


def run(name):
    host, mac = BOARDS[name]
    first = status(name)
    def query(sql):
        return p4.query(host, sql, mac=mac)

    def measure(sql, expected):
        times = []
        for _ in range(7):
            require(query(sql)["rows"] == expected, "incorrect result")
            board = p4.status(host)
            require(board["boot_id"] == first["boot_id"], "unexpected reboot")
            db = board["pg"]
            times.append(db["last_us"])
        print(sql, expected, "us", times, "median", median(times), "arena", db["last_arena_bytes"],
              "pages", db["pages"], flush=True)

    workload(query, measure, "probe_" + secrets.token_hex(4))
    last = status(name)
    require(last["boot_id"] == first["boot_id"] and last["pg"]["pages"] == first["pg"]["pages"],
            "state did not return to baseline")
    print("PASS", name)


def test_local(query, marker):
    def check(sql, expected):
        require(query(sql)["rows"] == expected, sql)
        print(sql, expected)

    workload(query, check, "probe_host")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--board", choices=list(BOARDS))
    target.add_argument("--local", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.board:
        with p4.cluster_lock():
            run(args.board)
    else:
        local(args.local or [".pg/host/pg"], test_local)
