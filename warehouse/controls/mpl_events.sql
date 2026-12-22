-- Input: regulatory volumes after scope, exclusions and event selection under 6993-У.
-- The group register drives the join so a missing partition cannot disappear.
with events as (
    select *, count(*) over (partition by org, event_id) as copies
    from mpl_events
    where (event_date >= date '2026-10-01' and event_date < date '2027-01-01')
       or event_date is null
), unmapped as (
    select distinct e.org from events e
    where not exists (
        select 1 from mpl_groups g
        where g.org = e.org and g.segment = e.segment and g.quarter_start = date '2026-10-01'
    )
), classified as (
    select org, segment, volume, over_5y, pdn_pct,
           case when segment = 'ddu' then collateral_pct <= 20
                when segment = 'housing' then collateral_pct > 80
                else false end as risky_collateral,
           case when event_date is null or event_id is null or copies <> 1
                  or volume is null or volume < 0 or pdn_pct is null or pdn_pct < 0
                  or (segment in ('ddu','housing') and (collateral_pct is null or collateral_pct < 0))
                  or (segment = 'ddu' and collateral_pct > 100)
                then 1 else 0 end as bad
    from events
), totals as (
    select org, segment, max(bad) as bad, sum(volume) as total,
           sum(case when (segment in ('ddu','housing') and (pdn_pct > 80 or risky_collateral))
                      or (segment not in ('ddu','housing') and pdn_pct > 50)
                    then volume else 0 end) as part1,
           sum(case when (segment in ('ddu','housing') and pdn_pct > 50 and risky_collateral)
                      or (segment not in ('ddu','housing') and pdn_pct > 80)
                    then volume else 0 end) as part2,
           case when count(over_5y) = count(*)
                then sum(case when over_5y then volume else 0 end) end as long_part
    from classified group by org, segment
)
select g.org, g.segment, g.scope, g.quarter_start,
       g.complete and t.bad = 0 and t.total = g.expected_volume
           and not exists (select 1 from unmapped u where u.org = g.org or u.org is null) as complete,
       g.closed, t.total, t.part1, t.part2, t.long_part
from mpl_groups g left join totals t on g.org = t.org and g.segment = t.segment
                                  and g.quarter_start = date '2026-10-01'
