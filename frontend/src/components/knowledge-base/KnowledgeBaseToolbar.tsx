import { Button, Card, Form, Spinner } from 'react-bootstrap';
import { FaSearch, FaWifi } from 'react-icons/fa';
import { docTypeMap, MARKDOWN_DOC_TYPE, uploadableDocTypes } from './types';

const docTypeOption = (value: string) => (
  <option key={value} value={value}>{docTypeMap[value]}</option>
);

type KnowledgeBaseToolbarProps = {
  isOnline: boolean;
  docType: string;
  setDocType: (value: string) => void;
  uploading: boolean;
  projectId: number | null;
  onUpload: () => void;
  onFileChange: (file: File | null) => void;
  searchTerm: string;
  setSearchTerm: (value: string) => void;
  filterDocType: string;
  setFilterDocType: (value: string) => void;
  startDate: string;
  setStartDate: (value: string) => void;
  endDate: string;
  setEndDate: (value: string) => void;
  onSearch: () => void;
};

export function KnowledgeBaseToolbar({
  isOnline,
  docType,
  setDocType,
  uploading,
  projectId,
  onUpload,
  onFileChange,
  searchTerm,
  setSearchTerm,
  filterDocType,
  setFilterDocType,
  startDate,
  setStartDate,
  endDate,
  setEndDate,
  onSearch,
}: KnowledgeBaseToolbarProps) {
  return (
    <Card className="search-card knowledge-toolbar-card panel-card">
      <Card.Body className="knowledge-toolbar-layout">
        <div role="group" aria-labelledby="knowledge-upload-title">
          <h2 id="knowledge-upload-title" className="knowledge-toolbar-title">上传文档</h2>
          <div className="knowledge-toolbar-upload-controls">
            <Form.Control
              type="file"
              size="sm"
              aria-label="选择上传文件"
              accept={docType === MARKDOWN_DOC_TYPE ? '.md' : undefined}
              onChange={(event: React.ChangeEvent<HTMLInputElement>) => onFileChange(event.target.files?.[0] ?? null)}
              disabled={!isOnline}
            />
            <Form.Select
              size="sm"
              aria-label="上传文档类别"
              value={docType}
              onChange={(event) => setDocType(event.target.value)}
              disabled={!isOnline}
            >
              {uploadableDocTypes.map(docTypeOption)}
            </Form.Select>
            <Button
              variant="primary"
              size="sm"
              aria-busy={uploading}
              onClick={onUpload}
              disabled={uploading || !projectId || !isOnline}
            >
              {uploading && <Spinner size="sm" animation="border" className="me-2" aria-hidden="true" />}
              {uploading ? '上传中' : '上传'}
            </Button>
          </div>
        </div>

        <div className="knowledge-toolbar-filter" role="group" aria-labelledby="knowledge-filter-title">
          <h2 id="knowledge-filter-title" className="knowledge-toolbar-title">筛选文档</h2>
          <div className="knowledge-toolbar-filter-controls">
            <div className="knowledge-toolbar-search">
              <FaSearch aria-hidden="true" />
              <Form.Control
                size="sm"
                aria-label="搜索文件名"
                placeholder="搜索文件名"
                value={searchTerm}
                onChange={(event) => setSearchTerm(event.target.value)}
              />
            </div>
            <Form.Select
              size="sm"
              aria-label="文档类型过滤"
              value={filterDocType}
              onChange={(event) => setFilterDocType(event.target.value)}
            >
              <option value="">全部类别</option>
              {Object.keys(docTypeMap).map(docTypeOption)}
            </Form.Select>
            <div className="knowledge-toolbar-dates" role="group" aria-label="上传日期范围">
              <label>
                <span className="knowledge-toolbar-date-label">开始日期</span>
                <Form.Control
                  size="sm"
                  type="date"
                  aria-label="开始日期"
                  value={startDate}
                  onChange={(event) => setStartDate(event.target.value)}
                />
              </label>
              <span className="knowledge-toolbar-date-separator" aria-hidden="true">至</span>
              <label>
                <span className="knowledge-toolbar-date-label">结束日期</span>
                <Form.Control
                  size="sm"
                  type="date"
                  aria-label="结束日期"
                  value={endDate}
                  onChange={(event) => setEndDate(event.target.value)}
                />
              </label>
            </div>
            <Button variant="outline-secondary" size="sm" onClick={onSearch}>查询</Button>
          </div>
        </div>
      </Card.Body>
    </Card>
  );
}

export function OfflineBanner({ isOnline }: { isOnline: boolean }) {
  if (isOnline) return null;
  return (
    <div className="alert alert-warning d-flex align-items-center py-2 mb-0" role="alert">
      <FaWifi className="me-2 offline-badge" />
      <strong>离线模式</strong>: 当前处于离线状态，部分功能不可用。
    </div>
  );
}
