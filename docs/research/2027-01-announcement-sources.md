# Exact times of quarterly results: allowed sources

The experiment needs the exchange's own publication time, with hour and minute, for at least 400 companies each season. Checked on 2 January 2027. Nothing was bought, and nobody was contacted.

| Source | What is known | Open question |
|---|---|---|
| **[TrueData](https://www.truedata.in/market-data-apis): possible blocker** | Its page lists paper trading and simulated trading among activities that must not be included in any application | Does that cover one person's private paper experiment? Get the answer in writing before paying |
| [TrueData](https://www.truedata.in/products/marketdataapi) | Offers NSE and BSE filings in real time through an API. Price on request | Is the time the exchange's own? May the data be stored and used for automated research? |
| NSE directly | About ₹5 lakh to ₹10.6 lakh a year, [from NSE's price list](https://nsearchives.nseindia.com/web/mediaattachment/2026-03/NSE_Pricing_file_-_Domestic_clients_20260309171343.pdf) as shown in search results. The file itself wasn't opened | Too expensive for now |
| [NSE RSS list](https://www.nseindia.com/static/rss-feed) | Feeds exist | No permission for automated use was found in [NSE's terms](https://nseindia.com/nse-terms-of-use) |
| **[Global Datafeeds, Nimble Insi8](https://globaldatafeeds.in/nimble-insi8/): ask first** | Sells announcements and quarterly results separately, for individuals too. Past filings by API, each linked to the exchange's original. Trial on request. Says it is an authorised vendor of NSE and BSE; a search result showed a similar name (Global Financial Datafeeds LLP) on NSE's list of real-time vendors. Its [terms](https://globaldatafeeds.in/terms-and-conditions) forbid passing data on and don't mention paper trading | Price, history and terms of use are given on request. Is its time the exchange's own? Times are in UTC |
| [Accord Fintech](https://www.accordfintech.com/market-data-feed) | Says it is an authorised BSE and NSE vendor, by FTP and API | Same questions. Aimed at businesses |
| [BSE directly](https://www.bseindia.com/market_data_products.html) | Sells corporate announcements and results, real-time and end of day | Price not confirmed: its [price list](https://www.bseindia.com/downloads1/Information_Products_Pricing_Sheet.pdf) couldn't be read here. End-of-day data is enough only if it keeps the time |
| [BSE, data for research](https://www.bseindia.com/downloads1/Data_seeking_Purpose_Research.pdf) | BSE has a request form for research data, under a [SEBI policy](https://www.bseindia.com/downloads1/SEBI_circular_Policy_Sharing_Data.pdf) | Are individuals eligible, and are announcement times included? Neither document was read. Ask datafeed.sales@bseindia.com |
| Upstox | No exchange publication times. Its news gives article times for seven days | Can't replace the exchange's time |
| Copying by hand | Allowed reading in a browser, free | 400 or more companies a season is a lot of work |
| Scrapers | Not authorised | Don't use |

Recommendation: ask Global Datafeeds first, for its announcements or earnings product only. Then BSE about research data. TrueData comes last, because its page lists paper trading as not allowed. Put question 7 first, because a "no" ends it. Until one agrees in writing, copying by hand is the only source known to be allowed. None of these claims of authorisation were checked with the exchanges.

## Message you can send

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
> 8. Which single product covers quarterly results for about 500 companies, and may I test it on one past season?
>
> Thank you.

## Test a sample before paying

1. Ask for 20 quarterly results from the last season, including some published in the evening and some during market hours.
2. Open each one on the exchange's website in your browser and compare the time. Note NSE and BSE separately, because a company often files with both at different minutes.
3. Every time must match to the minute, after changing UTC to Indian time. If not, it is the vendor's own receiving time and can't be used.
4. Check that at least 400 of the 500 companies are covered.

Also check that a sample contains both hour and minute. Dates alone are refused by the experiment.
