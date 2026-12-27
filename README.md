# stake-api

Unofficial Python client and GUI for the stake.com API. Needs Python 3.10 or newer.

## Install

```
pip install git+https://github.com/sid3131/stake-api-library
```

Or from a clone:

```
git clone https://github.com/sid3131/stake-api-library
cd stake-api-library
pip install .
```

The GUI uses `tkinter`. Some Linux distributions package it separately, for example as `python3-tk`.

## Setup

On stake.com go to Settings, then API, and copy your API key. Run `stake-api` and paste it into the
Settings window.

The key is saved unencrypted in `.stake-api.json` in your home folder. Anyone who has it can use
your account.

If you get a `ChallengeRequired` error, Cloudflare wants a cookie from a browser. Open stake.com,
press F12 and copy:

- the `cf_clearance` cookie, from Application > Cookies (Storage in Firefox)
- the output of `navigator.userAgent` in the console

Put both in Settings. The cookie only works from the same IP address and stops working after a
while.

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

`Stake()` uses the saved settings. You can also pass `api_key`, `user_agent` and `cf_clearance`
yourself.

| Use | For |
|---|---|
| `s.query` | Generated GraphQL queries |
| `s.mutation` | Generated GraphQL mutations. Needs `allow_mutations=True` |
| `s.subscribe` | Live events over a websocket |
| `s.casino` | Casino routes. Needs `allow_mutations=True` |
| `s.rest` | Wallet deposits and withdrawals, bet archive, play-session history, affiliate CSV files, feature flags |
| `s.paginate(method)` | Every row of a list query, fetched 50 at a time. Some lists stop at offset 1000 |
| `s.graphql(query, name=value)` | Your own GraphQL |
| `s.request(method, path, body)` | Any other route. Anything except GET needs `allow_mutations=True` |

Most `s.rest` downloads return CSV text. The play-session history route returned 404 as of December
2026.

Rate-limited requests (HTTP 429) are retried up to 6 times. Other HTTP errors raise `StakeError`.

### Changing your account or placing bets

`s.mutation` and `s.casino` can change your account or bet real money, so they only work with
`Stake(allow_mutations=True)`. Mutations with a `turnstileToken` argument need a token from Stake's
own page.

## GUI

Run `stake-api`, search for a request, fill in the form and press Send. Required fields have a `*`.
Enter lists as `a, b` or JSON.

- **All pages** fetches every page of a list query.
- **Copy as Python** copies the code for the current request.
- **Save...** writes the reply to a JSON or CSV file.

The GUI asks for confirmation before it sends a mutation or a bet.

## Updating the routes

When Stake changes its API, run this with your API key saved:

```
python -m stake_api.codegen
```

It downloads the JavaScript from stake.com and rewrites `routes.json` and `_generated.py` in the
installed package. To update a clone, install it with `pip install -e .` first.

## License

[MIT](LICENSE). The queries in `routes.json` come from stake.com. This project is not affiliated with
Stake.
