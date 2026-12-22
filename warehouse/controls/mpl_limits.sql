-- https://www.cbr.ru/rbr/dir_decisions/rsd_2026-07-24_35_01/ section 1(a,b).
-- Rates in percentage points. Compare volumes before display rounding.
with limits(segment, first_pct, second_pct, term_pct, allow_mfo) as (
    values ('card',10,0,0,true), ('cash',15,1,1,true),
           ('car',20,1,null,true), ('other_car',15,1,null,true),
           ('ddu',5,1,null,false), ('housing',15,5,null,false),
           ('house',28,3,null,false), ('other_mortgage',15,1,null,false)
), checks(rule) as (values ('first'),('second'),('term'),('scope')),
scoped as (
    select b.*, l.first_pct, l.second_pct,
           case when b.scope = 'universal' then l.term_pct end as term_pct,
           count(*) over (partition by b.org,b.segment,b.quarter_start) as copies
    from mpl_buckets b left join limits l
        on b.segment = l.segment and b.quarter_start = date '2026-10-01'
        and (b.scope = 'universal' or (b.scope = 'mfo' and l.allow_mfo))
), expanded as (
    select s.*, c.rule,
           case c.rule when 'first' then part1 when 'second' then part2 when 'term' then long_part end as part,
           case c.rule when 'first' then first_pct when 'second' then second_pct when 'term' then term_pct end as cap
    from scoped s cross join checks c
    where (first_pct is null and c.rule = 'scope')
       or (first_pct is not null and (c.rule in ('first','second') or (c.rule = 'term' and term_pct is not null)))
)
select org, segment, rule, part, total, cap,
       case when rule = 'scope' then 'unknown_scope'
            when org is null or copies <> 1 or complete is not true or closed is null
                 or total is null or total <= 0 or part1 is null or part2 is null
                 or part1 > total or part2 > part1 or part2 < 0
                 or (term_pct is not null and (long_part is null or long_part < 0 or long_part > total))
                 then 'data_quality'
            when part * 100 > total * cap then case when closed then 'above_limit' else 'provisional_above' end
            when not closed then 'provisional_within'
            else 'within' end as status
from expanded
