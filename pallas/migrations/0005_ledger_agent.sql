-- The agent that wrote an entry, where one did: the client its token was
-- issued to, or the token's `act` subject (STACK 16). Entries written before
-- this have none recorded.

ALTER TABLE ledger ADD COLUMN agent text;
