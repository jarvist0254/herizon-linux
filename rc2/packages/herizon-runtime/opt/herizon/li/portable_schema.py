"""Native portable record columns shared by OS stores and fixture migration."""

SCHEMA = {
    'conversations': 'id title created_at updated_at pinned archived_at active_branch_id project_id',
    'messages': 'id conversation_id role content model created_at',
    'switches': 'id conversation_id source target created_at',
    'checkpoints': 'id conversation_id summary_json start_message_id end_message_id source_hash created_at',
    'attachments': 'id conversation_id message_id original_name mime_type size_bytes sha256 relative_path kind extraction_status extracted_text reservation_id created_at',
    'projects': 'id root name created_at updated_at active',
    'project_details': 'project_id summary entrypoints config_notes source_hash current_hash updated_at',
    'refreshes': 'id project_id status truth complete created_at manifest_generation verified_current mode',
    'retrievals': 'id project_id source path content_hash line_start line_end excerpt status created_at manifest_generation verified_at verified_current',
    'changes': 'id project_id operation before_hash after_hash diff checkpoint_id created_at',
    'tests': 'id project_id label command status evidence created_at',
    'project_conversations': 'project_id conversation_id',
}
CONVERSATION_TABLES = ('conversations','messages','switches','checkpoints','attachments')
PROJECT_TABLES = ('projects','project_details','refreshes','retrievals','changes','tests','project_conversations')
