# Exact times of quarterly results: allowed sources

The experiment needs the exchange's own publication time, with hour and minute, for at least 400 companies each season. Checked on 2 January 2027. Nothing was bought, and nobody was contacted.

| Source | What is known | Open question |
|---|---|---|
| **[TrueData](https://www.truedata.in/market-data-apis): possible blocker** | Its page lists paper trading and simulated trading among activities that must not be included in any application | Does that cover one person's private paper experiment? Get the answer in writing before paying |
| [TrueData](https://www.truedata.in/products/marketdataapi) | Offers NSE and BSE filings in real time through an API. Price on request | Is the time the exchange's own? May the data be stored and used for automated research? |
| NSE directly | About ₹5 lakh to ₹10.6 lakh a year, [from NSE's price list](https://nsearchives.nseindia.com/web/mediaattachment/2026-03/NSE_Pricing_file_-_Domestic_clients_20260309171343.pdf) as shown in search results. The file itself wasn't opened | Too expensive for now |
| [NSE RSS list](https://www.nseindia.com/static/rss-feed) | Feeds exist | No permission for automated use was found in [NSE's terms](https://nseindia.com/nse-terms-of-use) |
| [Global Datafeeds](https://globaldatafeeds.in/) | Says it is an authorised vendor and lists corporate announcements | Same questions as TrueData |
| [Accord Fintech](https://www.accordfintech.com/market-data-feed) | Says it is an authorised BSE and NSE vendor, by FTP and API | Same questions. Aimed at businesses |
| [BSE directly](https://www.bseindia.com/market_data_products.html) | Sells corporate announcements and results, real-time and end of day | Price not confirmed. End-of-day data is enough only if it keeps the time |
| Upstox | No exchange publication times. Its news gives article times for seven days | Can't replace the exchange's time |
| Copying by hand | Allowed reading in a browser, free | 400 or more companies a season is a lot of work |
| Scrapers | Not authorised | Don't use |

Recommendation: send the same message to TrueData and Global Datafeeds, with question 7 first, because a "no" ends it. Until one agrees in writing, copying by hand is the only source known to be allowed. None of these claims of authorisation were checked with the exchanges.

## Message you can send to TrueData

> Hello,
>
> I am an individual in India building a private research tool. I need corporate announcements from NSE and BSE, mainly quarterly financial results.
>
> 1. Does each announcement include the exchange's own publication time, to the second, with the time zone?
> 2. Is it the original time, or the time you received it? Are corrections kept as separate records?
> 3. Can I request past announcements, and how far back?
> 4. Does the licence let one person store the data and use it in automated research that is not shared?
> 5. Are you authorised by NSE and BSE to supply this data?
> 6. What does it cost per month, including taxes, and is there a trial?
> 7. I use the times in a private paper-trading experiment: no customers, no display to others, no real orders. Is that allowed under your and the exchanges' rules?
>
> Thank you.

Before paying, check that a sample contains both hour and minute. Dates alone are refused by the experiment.
