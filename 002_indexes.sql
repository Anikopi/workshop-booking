CREATE INDEX ix_workshops_start ON workshops(starts_at, id);
CREATE INDEX ix_bookings_workshop ON bookings(workshop_id);
CREATE INDEX ix_outbox_due ON outbox(done, retry_after);
CREATE INDEX ix_notifications_member ON notifications(member_id);
