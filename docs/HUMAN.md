# Steps only the owner can do

## Check the 5% bid-ask limit with a real option chain
No key was available, so the limit was only tried with made-up prices.
1. During market hours, look at XSP options 1 to 5 days from expiry in the Alpaca dashboard.
2. Take a put and a call with a delta near 0.20, and the options $5 further out.
3. For each one work out (ask - bid) / ((ask + bid) / 2).
4. If the cheap ones are usually above 5%, the program will almost never trade. Choose a new limit, change `max_spread_pct` in `agents/risk_manager.py`, and write the reason in `docs/DECISIONS.md`.
