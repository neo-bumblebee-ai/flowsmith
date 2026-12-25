# Putting the dashboard online

Mine is at [northwind.tail6ad8f5.ts.net](https://northwind.tail6ad8f5.ts.net), set up as described here. It is offline when the machine it runs on is.

`make superset` starts a gateway on `http://127.0.0.1:8090`. It is the only address a tunnel should point at. It serves the Northwind Warehouse dashboard without a login and answers 404 to everything else.

| Address | For | Reaches |
|---|---|---|
| `127.0.0.1:8088` | You | All of Superset, with a login |
| `127.0.0.1:8090` | Visitors, through a tunnel | One dashboard, read only |

## Three layers

1. **Gateway** (`deploy/gateway/default.conf.template`). A list of allowed paths, a request limit per visitor, and no credentials passed through. The login page and the admin API are not on the list.
2. **Superset role.** Visitors get the built-in read-only Public role. It opens only dashboards with `public: true` in their YAML.
3. **Database login.** Superset connects as `bi_reader`, which can read the dashboard tables, cannot write, and is cut off after 15 seconds per query. It also cannot call the Postgres functions that run SQL passed as text (`query_to_xml` and its family), sleep, or take locks.

Data is synthetic. Do not put real data behind this gateway without a fresh review.

## Tailscale Funnel

Free, and gives a fixed `https://<machine>.<tailnet>.ts.net` address. It works while this machine is on and awake. In our tests each of its two entry points took 20 open connections, so about 40 people at once if they spread evenly. A first visit downloads 2.8 MB, so with 25 people arriving within 20 seconds most waited 40 to 55 seconds on a home connection.

```bash
tailscale funnel --bg 8090
```

Check what is exposed, and take it offline:

```bash
tailscale funnel status
```

```bash
tailscale funnel reset
```

Never point a tunnel at 8088.

## A different dashboard

Add a YAML file in `deploy/superset`, set `public: true`, and set `PUBLIC_DASHBOARD` in `.env` to its slug. The gateway serves one dashboard at a time.
