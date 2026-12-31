-- DuckDB. Only the 2025 EBA Transparency Exercise, one snapshot ID per file version.
-- Four input relations eba_{oth,mrk,cre,sov}_raw contain snapshot and the original
-- CSV fields as VARCHAR. This file opens no files and writes no persistent objects.
-- delta = reported - expected, never a supervisory verdict. See docs/EBA_BANK_MONITORING.md.
create or replace temp macro eba_key_ok(v, b, p) as (
    nullif(trim(v),'') is not null and regexp_full_match(b,'[A-Z0-9]{20}')
    and p in ('202409','202412','202503','202506')
);
create or replace temp macro eba_bank(b) as (upper(trim(b)) is distinct from repeat('X',20));
create or replace temp macro eba_quality(valid_key, n, unique_n, present, required) as (
    case when valid_key is not true then 'invalid_key'
         when n <> unique_n then 'duplicate'
         when present <> required then 'incomplete' end
);

create or replace temp view eba_capital as
select snapshot, LEI_Code as bank, Period, Item, try_cast(Amount as decimal(32,16)) as amount
from eba_oth_raw
where eba_bank(LEI_Code) and ASSETS_FV='0' and ASSETS_Stages='0' and Exposure='0' and Financial_instruments='0'
  and ((Sheet='Capital' and Item in ('2520101','2520102','2520133','2520138','2520140','2520141',
                                    '2520142','2520154','2520155','2520156','2520157'))
    or (Sheet='Leverage' and Item in ('2520901','2520903','2520905'))
    or (Sheet='RWA OV1' and Item in ('2520220','2520221','2520222')));

-- Compute only groups with the three required cells. The shared anchor also brings
-- entirely absent ratio rows to light even if another ratio in the release exists.
create or replace temp view eba_ratios as
with mapping(target, numerator, denominator) as (values
    ('2520140','2520102','2520138'), ('2520141','2520133','2520138'), ('2520142','2520101','2520138'),
    ('2520155','2520102','2520154'), ('2520156','2520133','2520154'), ('2520157','2520101','2520154'),
    ('2520905','2520901','2520903')
), cells as (
    select snapshot,bank,period,target as item,
           max(amount) filter (c.item=target) as observed,
           max(amount) filter (c.item=numerator) as top_amount,
           max(amount) filter (c.item=denominator) as base_amount,
           eba_quality(eba_key_ok(snapshot,bank,period),
             count(*) filter (c.item in (target,numerator,denominator)),
             count(distinct c.item) filter (c.item in (target,numerator,denominator)),
             count(amount) filter (c.item in (target,numerator,denominator)),3) as issue
    from eba_capital c cross join mapping
    where period is null or period not in ('202409','202412') or target not in ('2520155','2520156','2520157')
    group by snapshot,bank,period,target
), checked as (
    select *, coalesce(issue, case when base_amount<=0 then 'invalid_denominator' end) as quality from cells
)
select snapshot,bank,period,item,quality,
       case when quality is null then observed end as reported,
       case when quality is null then top_amount/base_amount end as expected,
       reported-expected as delta
from checked;

create or replace temp view eba_floor as
with cells as (
    select snapshot,bank,period, max(amount) filter (item='2520220') as observed,
           max(amount) filter (item='2520221') as original, max(amount) filter (item='2520222') as adjustment,
           case when count(*) filter (item='2520154')=1 then max(amount) filter (item='2520154') end as before_rwa,
           case when count(*) filter (item='2520138')=1 then max(amount) filter (item='2520138') end as after_rwa,
           eba_quality(eba_key_ok(snapshot,bank,period),count(*) filter (item like '25202%'),
                       count(distinct item) filter (item like '25202%'),
                       count(amount) filter (item like '25202%'),3) as issue
    from eba_capital
    where period is null or period not in ('202409','202412')
    group by snapshot,bank,period
), checked as (
    select *,coalesce(issue,case when adjustment<0 then 'negative' end) as quality from cells
)
select snapshot,bank,period,quality,
       case when quality is null then observed end as reported,
       case when quality is null then original+adjustment end as expected,
       reported-expected as delta,
       case when quality is null then before_rwa-original end as before_delta,
       after_rwa-reported as after_delta
from checked;

-- RWA OV1!C18:F20 and C27:F27, note B33. "Of which" does not promise a
-- partition. Only a source ledger can explain the residual (see Market Risk!B30).
create or replace temp view eba_market_scope as
with source_rows as (
    select snapshot, LEI_Code as bank, Period, Item, try_cast(Amount as decimal(32,16)) as amount
    from eba_oth_raw
    where eba_bank(LEI_Code) and ASSETS_FV='0' and ASSETS_Stages='0' and Exposure='0' and Financial_instruments='0'
      and Sheet='RWA OV1' and Item in ('2520210','2520211','2520212','2520219')
), cells as (
    select snapshot,bank,period,
           max(amount) filter (item='2520210') as market,
           max(amount) filter (item='2520211') as standardised,
           max(amount) filter (item='2520212') as ima,
           case when count(*) filter (item='2520219')=1 then max(amount) filter (item='2520219') end as other,
           eba_quality(eba_key_ok(snapshot,bank,period), count(*) filter (item<>'2520219'),
                       count(distinct item) filter (item<>'2520219'),
                       count(amount) filter (item<>'2520219'),3) as quality
    from source_rows group by snapshot,bank,period
)
select snapshot,bank,period,quality,
       case when period in ('202409','202412') then 'C 02.00'
            when period in ('202503','202506') then 'C 02.00.a' end as source_form,
       case when quality is null then market-standardised-ima end as unallocated,
       case when quality is null then market+other end as combined
from cells;

-- These two averages already include the bank's multiplication factors.
create or replace temp view eba_market as
with source_rows as (
    select snapshot, LEI_Code as bank, Period, Item, try_cast(Amount as decimal(32,16)) as amount
    from eba_mrk_raw
    where eba_bank(LEI_Code) and Sheet='Market Risk' and Portfolio='5' and MKT_Modprod='0' and Mkt_risk='0'
      and regexp_full_match(Item, '25204[0-9]1')
), cells as (
    select snapshot,bank,period, max(amount) filter (item='2520401') as observed,
           max(amount) filter (item in ('2520411','2520421')) as var_capital,
           max(amount) filter (item in ('2520431','2520441')) as stressed,
           max(amount) filter (item in ('2520451','2520461')) as migration,
           max(amount) filter (item in ('2520471','2520481','2520491')) as correlation,
           coalesce(eba_quality(eba_key_ok(snapshot,bank,period),count(*),count(distinct item),count(amount),10),
                    case when min(amount)<0 then 'negative' end) as quality
    from source_rows group by snapshot,bank,period
)
select snapshot,bank,period,quality,
       case when quality is null then observed end as reported,
       case when quality is null then 12.5*(var_capital+stressed+migration+correlation) end as expected,
       reported-expected as delta,
       case when quality is null then var_capital end as var_capital,
       case when quality is null then stressed end as stressed,
       case when quality is null then migration end as migration,
       case when quality is null then correlation end as correlation
from cells;

-- The two subsets can overlap. They are never added to the total; a missing
-- subset only prevents inference about the overlap.
create or replace temp view eba_npe as
with source_rows as (
    select snapshot, LEI_Code as bank, Period, Item, Perf_Status as segment,
           try_cast(Amount as decimal(32,16)) as amount
    from eba_cre_raw
    where eba_bank(LEI_Code) and Sheet='NPE' and Item in ('2520603','2520606') and Exposure='0'
      and Portfolio='0' and Country='0' and Country_rank='0' and NACE_codes='0'
      and ((Status='0' and Perf_Status in ('0','1','2','23')) or (Status='2' and Perf_Status='4'))
), cells as (
    select snapshot,bank,period,item,
           max(amount) filter (segment='0') as observed, max(amount) filter (segment='1') as performing,
           max(amount) filter (segment='2') as npe, max(amount) filter (segment='4') as defaulted,
           max(amount) filter (segment='23') as stage3,
           coalesce(eba_quality(eba_key_ok(snapshot,bank,period),
                       count(*) filter (segment in ('0','1','2')),
                       count(distinct segment) filter (segment in ('0','1','2')),
                       count(amount) filter (segment in ('0','1','2')),3),
                    case when min(amount) filter (segment in ('0','1','2'))<0 then 'negative' end) as quality,
           coalesce(eba_quality(eba_key_ok(snapshot,bank,period),
                       count(*) filter (segment in ('4','23')),
                       count(distinct segment) filter (segment in ('4','23')),
                       count(amount) filter (segment in ('4','23')),2),
                    case when min(amount) filter (segment in ('4','23'))<0 then 'negative' end) as subset_quality
    from source_rows group by snapshot,bank,period,item
), checked as (
    select *, case when quality is null and subset_quality is null
                   then greatest(defaulted,stage3)-npe end as excess from cells
)
select snapshot,bank,period,item,quality,
       case when quality is null then observed end as reported,
       case when quality is null then performing+npe end as expected,
       reported-expected as delta, subset_quality, excess>0 as subset_review,
       case when excess>0 then excess end as subset_excess,
       case when excess<=0 then greatest(defaulted+stage3-npe,0) end as overlap_min
from checked;

-- Keep accounting categories, country and measure separate. The RWA line
-- (2520822) has no maturity breakdown. Net positions may be negative.
create or replace temp view eba_maturity as
with source_rows as (
    select snapshot, LEI_Code as bank, Period, Country, Item, Accounting_portfolio, Maturity,
           try_cast(Amount as decimal(32,16)) as amount
    from eba_sov_raw
    where eba_bank(LEI_Code) and Sheet='Sovereign' and regexp_full_match(Item, '25208(1[0-9]|2[01])')
), cells as (
    select snapshot,bank,period,country,item,accounting_portfolio,
           max(amount) filter (maturity='8') as observed, sum(amount) filter (maturity<>'8') as split_amount,
           eba_quality(eba_key_ok(snapshot,bank,period) and nullif(trim(country),'') is not null
                     and nullif(trim(accounting_portfolio),'') is not null
                     and count(*) filter (maturity in ('1','2','3','4','5','6','7','8'))=count(*),
                     count(*),count(distinct maturity),count(amount),8) as quality
    from source_rows group by snapshot,bank,period,country,item,accounting_portfolio
)
select snapshot,bank,period,country,item,accounting_portfolio,quality,
       case when quality is null then observed end as reported,
       case when quality is null then split_amount end as expected,
       reported-expected as delta
from cells;
