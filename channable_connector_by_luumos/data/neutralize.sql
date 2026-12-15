-- Runs only on a neutralized copy (test and staging databases), never on
-- production. Keeps a copy from telling real marketplaces about shipments,
-- cancellations and stock.

UPDATE luumos_channable_connector
   SET api_token = NULL,
       feed_token = NULL,
       feed_enabled = false,
       state = 'draft';

UPDATE luumos_channable_job
   SET state = 'cancelled'
 WHERE state = 'pending';
