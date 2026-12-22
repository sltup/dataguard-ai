-- 762-П, 5.4, 7.7, 9.5. Input dates are local calendar dates.
with documents as (
    select org, doc, count(*) as copies, min(kind) as kind, min(issued) as issued
    from payment_orders group by org, doc
), attempts as (
    select org, doc, attempt, count(*) as copies, min(submitted) as submitted
    from presentations group by org, doc, attempt
)
select a.org, a.doc, a.attempt,
       case when d.copies = 1 and a.copies = 1 then a.submitted - d.issued end as elapsed_days,
       case when a.attempt is null or a.copies <> 1 or d.copies <> 1
                 or d.issued is null or a.submitted is null or a.submitted < d.issued then 'data_quality'
            when d.kind is null or d.kind not in ('payment','collection','demand') then 'unknown_scope'
            when a.submitted - d.issued > 10 then 'review'
            else 'within' end as status
from attempts a left join documents d on d.org = a.org and d.doc = a.doc
