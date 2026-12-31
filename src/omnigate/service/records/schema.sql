-- The records of one test run. Times are UTC text in whole seconds, so that they sort.
-- What must not exist twice is refused here, whatever the program does.

CREATE DOMAIN mode AS text NOT NULL DEFAULT '{mode}' CHECK (VALUE = '{mode}');  -- one mode for one database
CREATE DOMAIN moment AS text CHECK (VALUE ~ '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$');

CREATE TABLE run (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    mode mode,
    run text NOT NULL,
    recovery bigint NOT NULL CHECK (recovery > 0),
    change bigint NOT NULL DEFAULT 0,
    frozen boolean NOT NULL DEFAULT false,      -- by the operator
    recovering boolean NOT NULL DEFAULT false,  -- after a recovery, until the comparison is confirmed
    recovered bigint NOT NULL DEFAULT 0,        -- the change that stored the last recovery
    compared boolean NOT NULL DEFAULT false     -- the claims and the sign-outs were compared since
);

CREATE TABLE jobs (
    mode mode,
    job text PRIMARY KEY,
    accepted bigint NOT NULL,                   -- the change that added it, which is also its turn
    scope text NOT NULL,
    digest text NOT NULL,
    request jsonb,                              -- missing when only a comparison knows the job
    ring text,
    level integer CHECK (level = 1),
    claimed boolean NOT NULL DEFAULT false,
    stop moment,
    confirm boolean NOT NULL DEFAULT false,     -- waits for the right person after a recovery
    ended text CHECK (ended IN ('verified', 'stopped', 'decided', 'unsupported', 'claimed elsewhere')),
    waits text,                                 -- why it has no attempt, for the operator
    recorded boolean NOT NULL DEFAULT false,    -- the approval service recorded the outcome
    used boolean                                -- the owning domain approved the use, or refused it
);

CREATE TABLE receipts (
    mode mode,
    scope text NOT NULL,
    operation text NOT NULL,
    digest text NOT NULL,
    job text,
    answer jsonb NOT NULL,
    PRIMARY KEY (scope, operation)
);

CREATE TABLE approvals (
    mode mode,
    approval text PRIMARY KEY,
    job text NOT NULL REFERENCES jobs,
    added bigint NOT NULL
);

CREATE TABLE attempts (
    mode mode,
    job text NOT NULL REFERENCES jobs,
    number integer NOT NULL CHECK (number > 0),
    placed bigint NOT NULL,
    recovery bigint NOT NULL,
    machine text,                               -- missing when only a claim shows the job
    ring text,
    profile text,
    launcher jsonb,
    record jsonb,                               -- the attempt as the ring rules read it
    facts jsonb,                                -- what the ring rules read when it was placed
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'held', 'closed')),
    held text,                                  -- why it is held
    closed text CHECK (closed IN ('never started', 'verified', 'stopped', 'decided')),
    closing bigint,                             -- the change that closed it
    lists boolean NOT NULL DEFAULT false,       -- lists lost attempts, so only a decision closes it
    rebuilt boolean NOT NULL DEFAULT false,
    launched moment,                            -- the launch request may have left
    handed moment,                              -- given to a machine that asked for its next launch
    choice jsonb,
    worker text,
    copy integer,
    signout text CHECK (signout IN ('asked', 'given', 'refused')),
    allowed moment,                             -- the service said to go on with the start
    asked text,                                 -- a digest of that report, to tell the same one from another
    started moment,
    may_have_started boolean NOT NULL DEFAULT false,    -- the machine denied its start and described it too
    contact moment,
    covered moment,                             -- the end of the last signed copy of the worker record
    proof text CHECK (proof IN ('ended', 'never started')),
    clean boolean NOT NULL DEFAULT false,       -- proven that nothing of the attempt remains
    ending jsonb,                               -- what the machine's proof says about the end of the command
    alert moment,
    PRIMARY KEY (job, number),
    CHECK ((state = 'closed') = (closed IS NOT NULL)),
    CHECK ((state = 'closed') = (closing IS NOT NULL)),
    CHECK ((state = 'held') = (held IS NOT NULL)),
    CHECK ((choice IS NULL) = (worker IS NULL) AND (choice IS NULL) = (copy IS NULL)),
    CHECK (signout IS NULL OR choice IS NOT NULL),
    CHECK ((allowed IS NULL) = (asked IS NULL)),
    CHECK (NOT lists OR closed IS NULL OR closed = 'decided')
);
CREATE UNIQUE INDEX one_open_attempt ON attempts (job) WHERE state <> 'closed';

CREATE TABLE permits (
    mode mode,
    permit text PRIMARY KEY,
    job text NOT NULL,
    number integer NOT NULL,
    body jsonb NOT NULL,
    signature text NOT NULL,
    expires moment NOT NULL,
    UNIQUE (job, number),
    FOREIGN KEY (job, number) REFERENCES attempts
);

CREATE TABLE choices (
    mode mode,
    permit text NOT NULL REFERENCES permits,
    nonce text NOT NULL,
    choice jsonb NOT NULL,
    accepted boolean NOT NULL,
    counted boolean NOT NULL,                   -- refused because of the choice itself
    reason text,
    choices_left integer,                       -- as the refusal said it, because a repeat gets the same one
    at moment NOT NULL,
    PRIMARY KEY (permit, nonce),
    CHECK (accepted = (reason IS NULL)),
    CHECK (NOT (accepted AND counted))
);
CREATE UNIQUE INDEX one_accepted_choice ON choices (permit) WHERE accepted;

CREATE TABLE redemptions (
    mode mode,
    permit text PRIMARY KEY REFERENCES permits,
    nonce text NOT NULL,
    at moment NOT NULL
);

CREATE TABLE taken (
    mode mode,
    job text NOT NULL,
    number integer NOT NULL,
    worker text NOT NULL,
    copy integer NOT NULL,
    reported boolean NOT NULL DEFAULT false,    -- the factory confirmed the end of the sign-out
    freed bigint,
    PRIMARY KEY (job, number),
    FOREIGN KEY (job, number) REFERENCES attempts
);
CREATE UNIQUE INDEX one_attempt_for_a_copy ON taken (worker, copy) WHERE freed IS NULL;

CREATE TABLE reservations (
    mode mode,
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job text NOT NULL,
    number integer NOT NULL,
    machine text NOT NULL,
    ring text,                                  -- missing when a lost attempt names none
    record jsonb,
    charge bigint[] NOT NULL CHECK (array_length(charge, 1) = 4),
    status text NOT NULL CHECK (status IN ('reserved', 'running')),
    revision bigint NOT NULL,
    until moment NOT NULL,
    released bigint,
    how text,
    CHECK ((released IS NULL) = (how IS NULL))
);
-- The machine belongs to the key: a lost attempt can have the number of a later one.
CREATE UNIQUE INDEX one_place_for_an_attempt ON reservations (job, number, machine) WHERE released IS NULL;

CREATE TABLE listed (
    mode mode,
    job text NOT NULL,
    number integer NOT NULL,
    under integer NOT NULL,                     -- the held attempt that lists it
    machine text NOT NULL,
    worker text,
    copy integer,
    lost text NOT NULL,                         -- the whole attempt, or the steps that it lost
    proof text CHECK (proof IN ('ended', 'never started', 'checked')),
    out boolean NOT NULL DEFAULT true,          -- the factory still shows a sign-out
    may_have_started boolean NOT NULL DEFAULT false,    -- the machine's journal or its own words show a start
    ending jsonb,
    PRIMARY KEY (job, number, machine),
    FOREIGN KEY (job, under) REFERENCES attempts ON UPDATE CASCADE  -- a rebuilt attempt may get a higher number
);

CREATE TABLE results (
    mode mode,
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job text,
    number integer,
    machine text NOT NULL,
    body jsonb NOT NULL,
    digest text NOT NULL,
    at moment NOT NULL,
    state text NOT NULL CHECK (state IN ('recorded', 'waiting', 'refused', 'verified')),
    reason text,
    missing text[] NOT NULL DEFAULT '{}'        -- measured use that the machine left out
);
CREATE UNIQUE INDEX one_verified_result ON results (job) WHERE state = 'verified';
CREATE UNIQUE INDEX one_result_in_question ON results (job, number) WHERE state = 'waiting';

CREATE TABLE messages (
    mode mode,
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    part text NOT NULL,
    call text NOT NULL,
    key text NOT NULL,
    body jsonb NOT NULL,
    job text,
    number integer,
    confirmed moment,
    answer jsonb,
    UNIQUE (part, call, key)
);
CREATE INDEX unconfirmed ON messages (id) WHERE confirmed IS NULL;

CREATE TABLE machines (
    mode mode,
    machine text PRIMARY KEY,
    report jsonb,
    reported moment,
    contact moment,
    called boolean NOT NULL DEFAULT false,      -- its journal mark must exist from now on, see journals.py
    out boolean NOT NULL DEFAULT false,         -- out of service
    taken_out boolean NOT NULL DEFAULT false,   -- by an operator, and not only because it lost its journal
    why text,
    left_service bigint,
    returned_service bigint,
    refuses bigint NOT NULL DEFAULT 0,          -- permits placed up to this change stay refused
    journal jsonb,
    compared boolean NOT NULL DEFAULT false,
    lost boolean NOT NULL DEFAULT false,        -- its journal was lost before it was compared
    confirmed boolean NOT NULL DEFAULT false
);

CREATE TABLE returned (
    mode mode,
    job text NOT NULL REFERENCES jobs,
    machine text NOT NULL,
    why text NOT NULL,
    copies text NOT NULL,                       -- the digest of what the machine reported then
    PRIMARY KEY (job, machine)
);

CREATE TABLE stops (
    mode mode,
    job text NOT NULL,                          -- a job that the database has lost
    scope text NOT NULL,
    who text NOT NULL,
    at moment NOT NULL,
    PRIMARY KEY (job, scope)
);

CREATE TABLE events (
    mode mode,
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    change bigint NOT NULL,
    at moment NOT NULL,
    kind text NOT NULL,
    who text,
    job text,
    number integer,
    machine text,
    body jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX events_of_a_job ON events (job, id);

CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is never changed or removed', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END $$;

CREATE TRIGGER events_stay BEFORE UPDATE OR DELETE OR TRUNCATE ON events
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER redemptions_stay BEFORE UPDATE OR DELETE OR TRUNCATE ON redemptions
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER receipts_stay BEFORE UPDATE OR DELETE OR TRUNCATE ON receipts
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER choices_stay BEFORE UPDATE OR DELETE OR TRUNCATE ON choices
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();

CREATE FUNCTION number_goes_up() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.number <= (
        SELECT coalesce(max(number), 0) FROM (
            SELECT number FROM attempts WHERE job = NEW.job
            UNION ALL SELECT number FROM listed WHERE job = NEW.job
        ) AS known
    ) THEN
        RAISE EXCEPTION 'attempt numbers of a job only go up' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER numbers BEFORE INSERT ON attempts FOR EACH ROW EXECUTE FUNCTION number_goes_up();

CREATE FUNCTION attempt_stays() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state = 'closed' AND NEW.state <> 'closed' THEN
        RAISE EXCEPTION 'a closed attempt stays closed' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.choice IS NOT NULL AND NEW.choice IS DISTINCT FROM OLD.choice THEN
        RAISE EXCEPTION 'an accepted choice stays' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.allowed IS NOT NULL AND (NEW.allowed, NEW.asked) IS DISTINCT FROM (OLD.allowed, OLD.asked) THEN
        RAISE EXCEPTION 'a start that was allowed stays allowed' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER attempts_stay BEFORE UPDATE ON attempts FOR EACH ROW EXECUTE FUNCTION attempt_stays();

CREATE FUNCTION released_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.released IS NOT NULL THEN
        RAISE EXCEPTION 'a reservation is released once' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER released BEFORE UPDATE ON reservations FOR EACH ROW EXECUTE FUNCTION released_once();

CREATE FUNCTION job_stays_ended() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.ended IS NOT NULL AND NEW.ended IS DISTINCT FROM OLD.ended THEN
        RAISE EXCEPTION 'a job that has ended stays ended' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.stop IS NOT NULL AND NEW.stop IS NULL THEN
        RAISE EXCEPTION 'a stop stays' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER jobs_stay BEFORE UPDATE ON jobs FOR EACH ROW EXECUTE FUNCTION job_stays_ended();
