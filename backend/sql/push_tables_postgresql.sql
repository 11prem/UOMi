-- UOMi: push notification tables (Member 5) for PostgreSQL.
--
-- You normally do NOT need to run this: the API creates any missing table when it starts (`create_all`), and it never
-- changes a table that already exists. Run it in pgAdmin only if you prefer to create the tables yourself first.
--   pgAdmin: right-click your database > Query Tool > paste this whole file > press F5.
--
-- Safe to run twice (IF NOT EXISTS). It adds three tables and touches nothing else: no existing table or column changes,
-- and no existing data is read or moved. Generated from the models by SQLAlchemy's PostgreSQL dialect (backend/app/models/
-- device_registration.py, push_delivery.py, reminder.py); it needs the users, notifications and settlements tables to exist.

CREATE TABLE IF NOT EXISTS device_registrations (
	id SERIAL NOT NULL, 
	user_id INTEGER NOT NULL, 
	platform VARCHAR(10) NOT NULL, 
	provider VARCHAR(20) NOT NULL, 
	push_endpoint VARCHAR(1000), 
	public_key VARCHAR(255), 
	auth_secret VARCHAR(255), 
	is_active BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_device_registrations_endpoint UNIQUE (push_endpoint), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_device_registrations_last_seen_at ON device_registrations (last_seen_at);
CREATE INDEX IF NOT EXISTS ix_device_registrations_user_id ON device_registrations (user_id);

CREATE TABLE IF NOT EXISTS push_deliveries (
	id SERIAL NOT NULL, 
	notification_id INTEGER NOT NULL, 
	device_registration_id INTEGER NOT NULL, 
	attempts INTEGER NOT NULL, 
	next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_push_deliveries_card_device UNIQUE (notification_id, device_registration_id), 
	FOREIGN KEY(notification_id) REFERENCES notifications (id) ON DELETE CASCADE, 
	FOREIGN KEY(device_registration_id) REFERENCES device_registrations (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_push_deliveries_device_registration_id ON push_deliveries (device_registration_id);
CREATE INDEX IF NOT EXISTS ix_push_deliveries_next_attempt_at ON push_deliveries (next_attempt_at);
CREATE INDEX IF NOT EXISTS ix_push_deliveries_notification_id ON push_deliveries (notification_id);

CREATE TABLE IF NOT EXISTS settlement_reminders (
	id SERIAL NOT NULL, 
	settlement_id INTEGER NOT NULL, 
	reminder_day INTEGER NOT NULL, 
	sent_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_settlement_reminders_settlement_day UNIQUE (settlement_id, reminder_day), 
	FOREIGN KEY(settlement_id) REFERENCES settlements (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_settlement_reminders_settlement_id ON settlement_reminders (settlement_id);
