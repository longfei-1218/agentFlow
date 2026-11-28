/** 用户文件与 Skill 库（与后端 app/models/library.py 对齐）。 */
export interface AgentFile {
  id: string;
  filename: string;
  extension: string;
  sizeBytes: number;
  textChars: number;
  truncated: boolean;
  createdAt: string;
}

export interface SkillFile {
  path: string;
  isText: boolean;
  sizeBytes: number;
  content: string | null;
}

export interface Skill {
  id: string;
  name: string;
  description: string;
  isPublic: boolean;
  isOwner: boolean;
  sourceFilename: string;
  contentChars: number;
  fileCount: number;
  packageBytes: number;
  createdAt: string;
  updatedAt: string;
}

export interface SkillDetail extends Skill {
  content: string;
  files: SkillFile[];
}
