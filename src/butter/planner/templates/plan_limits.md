Worker limits (split the plan to fit them):
The worker handles at most {{max_files_per_unit}} file(s) per unit and follows the {{instruction_style}} instruction style; split accordingly.
Style guide: exact_diff means one file per unit with the exact change named; goal_constraints means a goal plus files and constraints; full_context means a goal over several files.
Maximums: {{max_units}} units, {{max_total_files}} files in total, description at most {{max_description}} characters.
