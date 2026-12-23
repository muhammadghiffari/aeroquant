# Steps only the owner can do

## Check the 5% bid-ask limit with a real option chain
No key was available, so the limit was only tried with made-up prices.
1. During market hours, look at XSP options 1 to 5 days from expiry in the Alpaca dashboard.
2. Take a put and a call with a delta near 0.20, and the options $5 further out.
3. For each one work out (ask - bid) / ((ask + bid) / 2).
4. If the cheap ones are usually above 5%, the program will almost never trade. Choose a new limit, change `max_spread_pct` in `agents/risk_manager.py`, and write the reason in `docs/DECISIONS.md`.

## Replace old keys
Keys that were used through the old third-party gateway should be treated as known to others. Make new ones at the provider and delete the old ones.

## Before the repo is opened to the public
`docs/START-HERE.md` on the branch `strategy/radith` holds the public address of a server on 4 lines. The branch belongs to Radith, so nothing was changed there.
1. Agree with Radith to remove those lines.
2. Removing them does not clean the git history. Find out if the server is still in use, then decide if the history matters.
