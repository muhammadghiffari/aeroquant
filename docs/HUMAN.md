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

## Optional: one cycle on the paper account
This was never run, because it needs your keys. Nothing here uses real money.
1. Copy `.env.example` to `.env` and fill in the paper keys, the account number (it starts with PA) and an Anthropic key.
2. Make a file with real market data in the form of `data_engine/recorded.py`, with `"generated": false`, less than 5 minutes old. The program has no recorder for this. The hard part is one year of XSP implied volatility.
3. Run `python run_cycle.py --replay <your file> --model live --broker paper --max-usd 1.00` during market hours, and leave it running until it stops.
4. If it was stopped with a position open, run `python run_cycle.py --broker paper`. It only watches and closes.

## Optional: the validator on real prices
Make a CSV with the columns `date,close,vix` (daily closes of the S&P 500 and of the VIX), then run `python win_rate_validator.py <file>`. Check that the source allows you to use the data, and do not put the file in the repo if it does not allow sharing.

## Read the branch and bring it to `main`
Nothing was pushed. The work is on the local branch `final/end-to-end`; `main` holds only the old plan and two scripts.
1. Read the changes: `git log --stat origin/strategy/ghiffari..final/end-to-end`.
2. The push address of this clone was switched off. Set it again with `git remote set-url --push origin https://github.com/muhammadghiffari/aeroquant`.
3. Push the branch, open a pull request to `main`, wait until CI is green, then merge.

## Ask the team before the release
The README names Amil, Radith and Raka. Ask each of them if the name may be there and if the sentence is right.
- The sentences about Amil and Radith come from what is on their branches.
- Raka has no branch and no commits in this repo, so the README says only that. Replace the sentence with what Raka really did, if you know more.
- The branch `strategy/radith` is named without a link, because of the server address on it.
