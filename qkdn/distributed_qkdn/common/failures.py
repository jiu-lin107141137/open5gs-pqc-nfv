"""Public metadata codes; never propagate arbitrary exception text."""
KEY_FAILURE_CODES = frozenset({
    'relay_admission_full', 'relay_admission_timeout', 'relay_no_paired_route',
    'relay_journal_full', 'relay_outcome_uncertain', 'relay_unavailable_or_uncertain',
    'insufficient_local_keys', 'delivery_outcome_uncertain', 'delivery_rejected',
    'key_unavailable_or_unauthorized', 'key_service_unavailable_or_uncertain',
    'key_service_rejected', 'key_delivery_unclassified', 'key_response_invalid_or_unreadable',
})

TEST_FAILURE_CODES = KEY_FAILURE_CODES | frozenset({
    'test_check_failed', 'network_readiness_timeout', 'docker_operation_failed',
    'key_response_invalid', 'key_delivery_mismatch', 'repeated_retrieval_accepted',
    'grant_expired_before_retrieval', 'grant_already_delivered', 'grant_missing_at_destination',
    'grant_quarantined_before_retrieval', 'grant_sae_pair_mismatch',
    'orphan_retirement_timeout',
    'inventory_no_suitable_keys', 'inventory_control_changed', 'inventory_target_changed',
    'inventory_recovery_timeout', 'inventory_pre_restart_state_changed',
    'relay_expiry_inventory_timeout', 'relay_expiry_marker_missing', 'relay_expiry_hop_not_rejected',
    'relay_expiry_unexpected_grant', 'relay_expiry_key_audit_failed',
})
