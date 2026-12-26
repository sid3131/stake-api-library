# stake-api

Unofficial Python client and GUI for the stake.com API. Needs Python 3.10 or newer.

## Install

Clone the repo, then in its folder run:

```
pip install .
```

## Setup

On stake.com go to Settings, then API, and copy your API key. Run `stake-api` and paste it into the Settings window.

The key is saved unencrypted in `.stake-api.json` in your home folder. Anyone who has it can use your account.

If you get a `ChallengeRequired` error, Cloudflare wants a cookie from a browser. Open stake.com, press F12 and copy:

- the `cf_clearance` cookie, from Application > Cookies (Storage in Firefox)
- the output of `navigator.userAgent` in the console

Put both in Settings. The cookie only works from the same IP address and stops working after a while.

## GUI

Required fields have a `*`. Enter lists as `a, b` or JSON.

## Python

```python
from stake_api import Stake

s = Stake()
print(s.query.user_balances())

for d in s.paginate(s.query.deposit_list):
    print(d["createdAt"], d["amount"], d["currency"])

print(s.rest.wallet_withdrawals())

for bet in s.subscribe.all_house_bets_subscription():
    print(bet)
```

`Stake()` uses the saved settings. You can also pass `api_key`, `user_agent` and `cf_clearance` yourself.

`s.mutation` and `s.casino` can change your account or place bets, so they only work with
`Stake(allow_mutations=True)`. Mutations with a `turnstileToken` argument need a token from Stake's own page.

To send your own query use `s.graphql(query, name=value)`. For anything else there's `s.request(method, path, body)`.

The API returns up to 50 rows at a time. Rate limited requests are retried.

## Updating the routes

When Stake changes its API, run `python -m stake_api.codegen`.

## License

MIT. The queries in `routes.json` come from stake.com. This project is not affiliated with Stake.
