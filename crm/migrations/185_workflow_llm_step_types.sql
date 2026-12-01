-- Allow lightweight 'llm' and 'classify' workflow step types in workflow_run_steps.
ALTER TABLE workflow_run_steps DROP CONSTRAINT IF EXISTS workflow_run_steps_step_type_check;
ALTER TABLE workflow_run_steps ADD CONSTRAINT workflow_run_steps_step_type_check
    CHECK (step_type IN ('agent', 'tool', 'condition', 'transform',
                         'noop', 'parallel', 'approval', 'llm', 'classify'));
