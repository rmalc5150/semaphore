-- Forward-only migration for metadata_engine. Separate mention evidence from canonical identities.
USE metadata_engine;
CREATE TABLE IF NOT EXISTS entity_mention_intake (
  mention_id binary(16) NOT NULL,
  observation_id char(68) CHARACTER SET ascii NOT NULL,
  artifact_sha256 char(64) CHARACTER SET ascii NOT NULL,
  artifact_uri varchar(2048),
  evidence_id varchar(128) CHARACTER SET ascii NOT NULL,
  locator_json json NOT NULL,
  passage_id varchar(32) CHARACTER SET ascii NOT NULL,
  name_original varchar(1024) NOT NULL,
  name_normalized varchar(1024) NOT NULL,
  entity_type varchar(64) NOT NULL,
  entity_subtype varchar(64),
  model_method varchar(128) NOT NULL,
  resolution_state enum('needs_resolution','linked_to_verified_entity') NOT NULL DEFAULT 'needs_resolution',
  resolved_entity_uuid binary(16),
  available_at datetime(6),
  PRIMARY KEY (mention_id),
  KEY news_entity_intake_observation (observation_id),
  KEY news_entity_intake_unresolved (resolution_state,entity_type,name_normalized(200)),
  CONSTRAINT news_entity_intake_verified_entity_fk FOREIGN KEY (resolved_entity_uuid) REFERENCES entities(entity_id),
  CONSTRAINT news_entity_intake_resolution_consistency CHECK (
     (resolution_state='needs_resolution' AND resolved_entity_uuid IS NULL) OR
     (resolution_state='linked_to_verified_entity' AND resolved_entity_uuid IS NOT NULL)
  )
) ENGINE=InnoDB;
